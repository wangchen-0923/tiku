"""真题库 · 写侧。

★ 分层约定：**只有这里写库**。视图做参数校验与权限，序列化器做字段校验，
  业务判据（重复卷、残缺卷、题号冲突、知识点跨课程）全部集中在本文件，
  这样 HTTP 路径与将来的批量导入路径共用同一套闸门。

四道闸门（都不是「顺手加的」，每条都对应一次会静默出错的数据状态）
------------------------------------------------------------------
1. **同课程 + 同年 + 同名 不许录两套。** 重复录入不报错，只会让画像
   把次数算成两倍，而两倍看起来完全正常。
2. **没录完不许标「已校对」。** `item_count` 是卷面题数，`items.count()`
   是已录题数；前者大于后者说明还缺题。缺题的卷子进了画像，
   「考了 11 次」里就有几次是残缺数据算出来的。
3. **题号在卷内唯一。** 卷面题号是老师翻卷子时的定位锚，两个 12 题会让
   「第 12 题解析错了」这类反馈没法落实。
4. **知识点必须属于本课程。** 跨课程挂点不会报错，但会让 A 课的画像里
   混进 B 课的题（热度榜按 `paper.course` 取数，点却来自别的课）。
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any, Iterable

from django.db import transaction

from apps.audit.models import AuditAction
from apps.audit.services import audit_log
from apps.common.constants import QuestionType
from apps.common.exceptions import ErrorCode, ZfError
from apps.knowledge.models import Course, KnowledgeNode
from apps.media.models import Asset

from .models import (
    DEFAULT_SPEC_RULES,
    ExamFolder,
    ExamItem,
    ExamItemFigure,
    ExamItemNode,
    ExamPaper,
    ExamProofreadSuggestion,
    ExamSpec,
    ExamSuggestionStatus,
    ExamType,
)

logger = logging.getLogger(__name__)


def _course_or_404(org_id: int, course_id: int) -> Course:
    course = Course.objects.for_org(org_id).filter(pk=course_id).first()
    if course is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="课程不存在")
    return course


def _normalize_ingest_answer(raw: dict[str, Any]) -> str:
    """把导题 raw_segment 里的答案结构归一为真题库 answer_text。"""
    ans = raw.get("answer")
    if isinstance(ans, dict):
        if ans.get("choice"):
            return str(ans["choice"]).strip().upper()
        if ans.get("choices"):
            return "".join(str(c).strip().upper() for c in ans["choices"] if c)
        if "value" in ans and ans["value"] is not None:
            val = ans["value"]
            if isinstance(val, bool) or raw.get("qtype") == QuestionType.TRUE_FALSE:
                return "对" if val in (True, "true", "True", "对", "T") else "错"
            if isinstance(val, list):
                return "".join(str(c).strip() for c in val if c)
            return str(val).strip()
        if ans.get("blanks"):
            return "；".join(str(b).strip() for b in ans["blanks"] if str(b).strip())
        if ans.get("text"):
            return str(ans["text"]).strip()
    elif isinstance(ans, list):
        return "".join(str(c).strip() for c in ans if c)
    elif ans not in (None, ""):
        return str(ans).strip()
    return str(raw.get("answer_raw") or "").strip()


def _folder_or_400(org_id: int, folder_id: int) -> ExamFolder:
    folder = ExamFolder.objects.for_org(org_id).filter(pk=folder_id).first()
    if folder is None:
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="文件夹不存在")
    return folder


class ExamFolderService:
    """真题文件夹树（机构内，最多 5 级，安全删除不删真题卷）。"""

    MAX_DEPTH = 5

    @staticmethod
    def must_get(org_id: int, folder_id: int) -> ExamFolder:
        folder = ExamFolder.objects.for_org(org_id).filter(pk=folder_id).first()
        if folder is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="文件夹不存在")
        return folder

    @staticmethod
    def _depth_of(folders_by_id: dict[int, ExamFolder], folder_id: int) -> int:
        depth = 0
        cur_id: int | None = folder_id
        seen: set[int] = set()
        while cur_id is not None and cur_id in folders_by_id and cur_id not in seen:
            seen.add(cur_id)
            depth += 1
            cur_id = folders_by_id[cur_id].parent_id
        return depth

    @staticmethod
    def _subtree_height(children_map: dict[int | None, list[ExamFolder]], folder_id: int) -> int:
        kids = children_map.get(folder_id) or []
        if not kids:
            return 1
        return 1 + max(ExamFolderService._subtree_height(children_map, k.id) for k in kids)

    @staticmethod
    def descendant_ids(org_id: int, folder_id: int) -> list[int]:
        ExamFolderService.must_get(org_id, folder_id)
        rows = list(ExamFolder.objects.for_org(org_id).values_list("id", "parent_id"))
        children_map: dict[int | None, list[int]] = {}
        for fid, pid in rows:
            children_map.setdefault(pid, []).append(fid)
        out: list[int] = []
        stack = [folder_id]
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            out.append(cur)
            stack.extend(children_map.get(cur) or [])
        return out

    @staticmethod
    def tree(
        *,
        org_id: int,
        course_id: int | None = None,
        exam_type: str | None = None,
    ) -> dict[str, Any]:
        from django.db.models import Count

        folders = list(ExamFolder.objects.for_org(org_id).order_by("sort_order", "id"))
        folders_by_id = {f.id: f for f in folders}

        pqs = ExamPaper.objects.for_org(org_id)
        if course_id:
            pqs = pqs.filter(course_id=course_id)
        if exam_type:
            pqs = pqs.filter(exam_type=exam_type)

        counts_by_folder: dict[int | None, int] = {}
        for row in pqs.values("folder_id").annotate(cnt=Count("id")):
            counts_by_folder[row["folder_id"]] = int(row["cnt"] or 0)

        children_map: dict[int | None, list[ExamFolder]] = {}
        for f in folders:
            pid = f.parent_id if f.parent_id in folders_by_id else None
            children_map.setdefault(pid, []).append(f)

        flat: list[dict[str, Any]] = []

        def build_node(f: ExamFolder, depth: int, prefix: str) -> dict[str, Any]:
            direct_cnt = counts_by_folder.get(f.id, 0)
            path = f"{prefix} / {f.name}" if prefix else f.name
            flat_entry = {
                "id": f.id,
                "name": f.name,
                "parent_id": f.parent_id,
                "sort_order": f.sort_order,
                "depth": depth,
                "path": path,
                "paper_count": direct_cnt,
            }
            flat.append(flat_entry)
            child_nodes = [
                build_node(c, depth + 1, path)
                for c in (children_map.get(f.id) or [])
            ]
            total_cnt = direct_cnt + sum(c["total_paper_count"] for c in child_nodes)
            return {
                "id": f.id,
                "name": f.name,
                "parent_id": f.parent_id,
                "sort_order": f.sort_order,
                "paper_count": direct_cnt,
                "total_paper_count": total_cnt,
                "children": child_nodes,
            }

        tree_nodes = [build_node(root, 1, "") for root in (children_map.get(None) or [])]
        all_count = sum(counts_by_folder.values())
        unfiled_count = counts_by_folder.get(None, 0)
        return {
            "all_count": all_count,
            "unfiled_count": unfiled_count,
            "tree": tree_nodes,
            "flat": flat,
        }

    @staticmethod
    def _assert_sibling_unique(
        *, org_id: int, parent_id: int | None, name: str, exclude_pk: int | None = None,
    ) -> None:
        qs = ExamFolder.objects.for_org(org_id).filter(parent_id=parent_id, name=name)
        if exclude_pk:
            qs = qs.exclude(pk=exclude_pk)
        if qs.exists():
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"同级目录下已存在「{name}」文件夹",
            )

    @staticmethod
    @transaction.atomic
    def create(
        *,
        org_id: int,
        name: str,
        parent_id: int | None = None,
        sort_order: int = 0,
    ) -> ExamFolder:
        clean = str(name or "").strip()
        if not clean:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="文件夹名称不能为空")
        if len(clean) > 80:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="文件夹名称不能超过 80 字")

        if parent_id is not None:
            _folder_or_400(org_id, parent_id)
            folders_by_id = {
                f.id: f for f in ExamFolder.objects.for_org(org_id)
            }
            if ExamFolderService._depth_of(folders_by_id, parent_id) >= ExamFolderService.MAX_DEPTH:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=f"文件夹最多支持 {ExamFolderService.MAX_DEPTH} 级嵌套",
                )

        ExamFolderService._assert_sibling_unique(
            org_id=org_id, parent_id=parent_id, name=clean,
        )
        return ExamFolder.objects.create(
            org_id=org_id,
            parent_id=parent_id,
            name=clean,
            sort_order=int(sort_order or 0),
        )

    @staticmethod
    @transaction.atomic
    def update(*, org_id: int, folder_id: int, **fields: Any) -> ExamFolder:
        folder = ExamFolderService.must_get(org_id, folder_id)
        mutable = {"name", "parent_id", "sort_order"}
        unknown = set(fields) - mutable
        if unknown:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"不支持修改的字段：{sorted(unknown)}",
            )

        new_name = str(fields.get("name", folder.name)).strip()
        if not new_name:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="文件夹名称不能为空")
        if len(new_name) > 80:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="文件夹名称不能超过 80 字")

        new_parent_id = fields["parent_id"] if "parent_id" in fields else folder.parent_id
        if new_parent_id is not None:
            _folder_or_400(org_id, new_parent_id)
            if new_parent_id in ExamFolderService.descendant_ids(org_id, folder.id):
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail="不能将文件夹移动到自身或子文件夹下",
                )
            folders = list(ExamFolder.objects.for_org(org_id))
            folders_by_id = {f.id: f for f in folders}
            children_map: dict[int | None, list[ExamFolder]] = {}
            for f in folders:
                children_map.setdefault(f.parent_id, []).append(f)
            parent_depth = ExamFolderService._depth_of(folders_by_id, new_parent_id)
            sub_h = ExamFolderService._subtree_height(children_map, folder.id)
            if parent_depth + sub_h > ExamFolderService.MAX_DEPTH:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=f"移动后深度超过 {ExamFolderService.MAX_DEPTH} 级上限",
                )

        if new_name != folder.name or new_parent_id != folder.parent_id:
            ExamFolderService._assert_sibling_unique(
                org_id=org_id, parent_id=new_parent_id, name=new_name, exclude_pk=folder.id,
            )

        folder.name = new_name
        folder.parent_id = new_parent_id
        if "sort_order" in fields and fields["sort_order"] is not None:
            folder.sort_order = int(fields["sort_order"])
        folder.save()
        return folder

    @staticmethod
    @transaction.atomic
    def remove(*, org_id: int, folder_id: int) -> dict[str, Any]:
        folder = ExamFolderService.must_get(org_id, folder_id)
        target_parent_id = folder.parent_id

        moved_papers = ExamPaper.objects.for_org(org_id).filter(folder_id=folder.id).update(
            folder_id=target_parent_id,
        )

        # 若提升后与目标同级重名，自动加后缀防撞唯一约束
        existing_names = set(
            ExamFolder.objects.for_org(org_id)
            .filter(parent_id=target_parent_id)
            .exclude(pk=folder.id)
            .values_list("name", flat=True)
        )
        children = list(ExamFolder.objects.for_org(org_id).filter(parent_id=folder.id))
        for child in children:
            child.parent_id = target_parent_id
            if child.name in existing_names:
                suffix = f"（{folder.name}）"
                child.name = f"{child.name[:80 - len(suffix)]}{suffix}"
            existing_names.add(child.name)
            child.save(update_fields=["parent", "name", "updated_at"])

        folder.delete()
        return {
            "deleted": True,
            "moved_papers": moved_papers,
            "moved_children": len(children),
        }


class ExamPaperService:
    """试卷。"""

    # ══════════════════════════════════════════════════════════
    #  内部闸门
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def _assert_unique(
        *, org_id: int, course_id: int, year: int | None, title: str,
        exclude_pk: int | None = None,
    ) -> None:
        qs = ExamPaper.objects.for_org(org_id).filter(
            course_id=course_id, year=year, title=title,
        )
        if exclude_pk:
            qs = qs.exclude(pk=exclude_pk)
        dup = qs.first()
        if dup is not None:
            raise ZfError(
                ErrorCode.EXAM_PAPER_DUPLICATE,
                detail=f"「{title}」（{year or '年份未填'}）已经录过了",
                extra={"paper_id": dup.pk},
            )

    @staticmethod
    def recorded_count(paper: ExamPaper) -> int:
        """已录题数。★ 用 `items` 反向管理器（已排除软删）。"""
        return paper.items.count()

    # ══════════════════════════════════════════════════════════
    #  写
    # ══════════════════════════════════════════════════════════

    @staticmethod
    @transaction.atomic
    def create(
        *,
        org_id: int,
        course_id: int,
        title: str,
        exam_type: str,
        year: int | None = None,
        region: str = "",
        item_count: int | None = None,
        total_score=None,
        source_file_id: int | None = None,
        source_batch_id: int | None = None,
        folder_id: int | None = None,
        note: str = "",
    ) -> ExamPaper:
        _course_or_404(org_id, course_id)
        title = title.strip()
        if not title:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="卷名不能为空")
        ExamPaperService._assert_unique(
            org_id=org_id, course_id=course_id, year=year, title=title,
        )
        if source_file_id:
            _asset_or_400(org_id, source_file_id)
        if folder_id is not None:
            _folder_or_400(org_id, folder_id)
        return ExamPaper.objects.create(
            org_id=org_id, course_id=course_id, title=title,
            exam_type=exam_type, year=year, region=region,
            item_count=item_count, total_score=total_score,
            source_file_id=source_file_id,
            source_batch_id=source_batch_id,
            folder_id=folder_id,
            note=note,
        )

    @staticmethod
    @transaction.atomic
    def update(*, org_id: int, paper_id: int, **fields: Any) -> ExamPaper:
        paper = ExamPaperService.must_get(org_id, paper_id)

        mutable = {
            "title", "exam_type", "year", "region",
            "item_count", "total_score", "source_file_id",
            "source_batch_id", "folder_id", "note",
        }
        unknown = set(fields) - mutable - {"verified"}
        if unknown:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"不支持修改的字段：{sorted(unknown)}",
            )

        # ★ 只有真正改了「年/名」才查重；每次保存都查会让「原样再存一次」
        #   把自己当成重复（它确实查到自己，但 exclude 掉就不会，
        #   这里显式只在变动时查，是为了避免一次多余的查询）。
        new_title = fields.get("title", paper.title)
        new_year = fields.get("year", paper.year)
        if new_title != paper.title or new_year != paper.year:
            ExamPaperService._assert_unique(
                org_id=org_id, course_id=paper.course_id,
                year=new_year, title=str(new_title).strip(),
                exclude_pk=paper.pk,
            )

        # ★ `verified` 不走 update：它必须过完整性闸门，只能经 `set_verified`。
        if "verified" in fields:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="标记已校对请走 POST /exams/papers/{id}/verify/",
            )

        if "title" in fields and not str(fields["title"]).strip():
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="卷名不能为空")

        if "source_file_id" in fields and fields["source_file_id"]:
            _asset_or_400(org_id, fields["source_file_id"])

        if "folder_id" in fields and fields["folder_id"] is not None:
            _folder_or_400(org_id, fields["folder_id"])

        for k, v in fields.items():
            if k == "title":
                v = str(v).strip()
            setattr(paper, k, v)
        paper.save()
        return paper

    @staticmethod
    @transaction.atomic
    def set_verified(*, org_id: int, paper_id: int, verified: bool) -> ExamPaper:
        """标记 / 取消「已人工校对」。

        ★★ 这道闸门是整个真题库的数据质量入口。`verified=True` 后，
          这套卷子的题会进考点画像、会被拿去算命题规范。
          所以要求：**卷面题数必须填**且**已录题数不少于它**。
          反过来（取消校对）一律放行 —— 收回权限不需要理由。
        """
        paper = ExamPaperService.must_get(org_id, paper_id)

        if verified:
            if paper.item_count is None:
                raise ZfError(
                    ErrorCode.EXAM_PAPER_INCOMPLETE,
                    detail="先填「卷面题数」再标记已校对 —— 否则没法判断这套卷录全了没有",
                    extra={"recorded_count": ExamPaperService.recorded_count(paper)},
                )
            recorded = ExamPaperService.recorded_count(paper)
            if recorded < paper.item_count:
                raise ZfError(
                    ErrorCode.EXAM_PAPER_INCOMPLETE,
                    detail=(
                        f"这套卷面共 {paper.item_count} 题，目前只录了 {recorded} 题，"
                        f"还差 {paper.item_count - recorded} 题"
                    ),
                    extra={
                        "item_count": paper.item_count,
                        "recorded_count": recorded,
                        "missing": paper.item_count - recorded,
                    },
                )

        paper.verified = verified
        paper.save(update_fields=["verified", "updated_at"])
        return paper

    @staticmethod
    @transaction.atomic
    def remove(*, org_id: int, paper_id: int) -> None:
        """软删一套卷。★ 卷内题目的关联表随 paper 一起留着（软删，可恢复）。"""
        paper = ExamPaperService.must_get(org_id, paper_id)
        paper.delete()

    @staticmethod
    def must_get(org_id: int, paper_id: int) -> ExamPaper:
        paper = ExamPaper.objects.for_org(org_id).filter(pk=paper_id).first()
        if paper is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="试卷不存在")
        return paper

    @staticmethod
    @transaction.atomic
    def backup_from_ingest_batch(
        *,
        org_id: int,
        batch_id: int,
        user=None,
        exam_meta: dict[str, Any] | None = None,
        only_confirmed: bool = True,
    ) -> dict[str, Any]:
        """从导题校对批次同步备份一套已校对真题到真题库。

        - 幂等：`source_batch_id=batch_id` 已存在时直接返回现有试卷信息。
        - 数据快照：克隆题干、归一化选项/答案/解析/知识点/配图，独立于 `Question`，
          保证题库后续改题不影响历史真题原貌。
        - 直接置 `verified=True` 且 `item_count=len(valid_items)`，即刻进入画像与 AI 学习池。
        """
        from apps.ingest.models import IngestBatch, IngestItemStatus

        batch = IngestBatch.objects.for_org(org_id).filter(pk=batch_id).first()
        if batch is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="导入批次不存在")

        meta: dict[str, Any] = dict(batch.exam_meta or {})
        if exam_meta:
            meta.update({k: v for k, v in exam_meta.items() if v is not None})

        existing = ExamPaper.objects.for_org(org_id).filter(source_batch_id=batch.id).first()
        if existing is not None:
            if meta.get("backed_up_paper_id") != existing.id:
                meta["enabled"] = True
                meta["backed_up_paper_id"] = existing.id
                batch.exam_meta = meta
                batch.save(update_fields=["exam_meta"])
            return {
                "paper_id": existing.id,
                "title": existing.title,
                "year": existing.year,
                "exam_type": existing.exam_type,
                "region": existing.region,
                "item_count": ExamPaperService.recorded_count(existing),
                "created": False,
                "already_backed_up": True,
            }

        raw_items = list(batch.items.order_by("seq"))
        valid_items = []
        for it in raw_items:
            raw = it.raw_segment or {}
            if (raw.get("kind") or "single") == "group":
                continue
            if it.status == IngestItemStatus.DISCARDED:
                continue
            if only_confirmed and it.status != IngestItemStatus.CONFIRMED and not it.question_id:
                continue
            stem = (raw.get("stem_text") or "").strip()
            if not stem:
                continue
            valid_items.append(it)

        if not valid_items:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="没有可备份的已确认题目（请先至少确认 1 道题）",
            )

        # 确定所属课程：meta.course_id -> batch.course_id -> scope[0] -> 题目知识点反推
        course_id = meta.get("course_id") or batch.course_id
        if not course_id:
            scope_ids = list(batch.scope_course_ids or [])
            if scope_ids:
                course_id = scope_ids[0]
        if not course_id:
            node_ids = [
                int((it.raw_segment or {}).get("node_id"))
                for it in valid_items
                if (it.raw_segment or {}).get("node_id")
            ]
            if node_ids:
                first_node = KnowledgeNode.objects.for_org(org_id).filter(id__in=node_ids).first()
                if first_node is not None:
                    course_id = first_node.course_id
        if not course_id:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="无法确定真题所属科目，请先选择课程或为题目挂载知识点",
            )
        _course_or_404(org_id, int(course_id))

        year_val = meta.get("year")
        if year_val in ("", None):
            year_int: int | None = None
        else:
            try:
                year_int = int(year_val)
            except (TypeError, ValueError) as exc:
                raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="真题年份必须是整数") from exc

        exam_type = str(meta.get("exam_type") or ExamType.GAOKAO)
        if exam_type not in ExamType.values:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail=f"不支持的试卷类型：{exam_type}")

        region = str(meta.get("region") or "").strip()[:64]
        first_asset_id = None
        for fk in (batch.file_keys or []):
            if isinstance(fk, int) or (isinstance(fk, str) and fk.isdigit()):
                if Asset.objects.for_org(org_id).filter(pk=int(fk)).exists():
                    first_asset_id = int(fk)
                    break

        title = str(meta.get("title") or "").strip()
        if not title:
            title = f"导题真题 #{batch.id}"
        title = title[:200]

        # 处理同课程+同年+同卷名冲突，避免撞唯一约束
        if ExamPaper.objects.for_org(org_id).filter(
            course_id=int(course_id), year=year_int, title=title,
        ).exists():
            suffix = f"（批次#{batch.id}）"
            title = f"{title[:200 - len(suffix)]}{suffix}"

        paper = ExamPaper.objects.create(
            org_id=org_id,
            course_id=int(course_id),
            title=title,
            exam_type=exam_type,
            year=year_int,
            region=region,
            item_count=len(valid_items),
            verified=True,
            source_file_id=first_asset_id,
            source_batch_id=batch.id,
            note=f"由导题校对批次 #{batch.id} 同步备份",
        )

        diff_to_p = {
            1: Decimal("0.90"),
            2: Decimal("0.75"),
            3: Decimal("0.60"),
            4: Decimal("0.40"),
            5: Decimal("0.25"),
        }

        all_node_ids = {
            int((it.raw_segment or {}).get("node_id"))
            for it in valid_items
            if (it.raw_segment or {}).get("node_id")
        }
        valid_nodes_map = {
            n.id: n
            for n in KnowledgeNode.objects.filter(id__in=all_node_ids)
            if not n.course_id or n.course_id == int(course_id)
        }

        all_asset_ids = {
            int(f.get("asset_id"))
            for it in valid_items
            for f in ((it.raw_segment or {}).get("figures") or [])
            if isinstance(f, dict) and f.get("asset_id")
        }
        valid_asset_ids = set(
            Asset.objects.for_org(org_id).filter(id__in=all_asset_ids).values_list("id", flat=True)
        )

        for seq_idx, it in enumerate(valid_items, start=1):
            raw = it.raw_segment or {}
            kind = raw.get("kind") or "single"
            stem_text = (raw.get("stem_text") or "").strip()
            if kind == "single":
                sm_obj = raw.get("shared_material")
                if isinstance(sm_obj, dict):
                    mat_txt = (sm_obj.get("text") or sm_obj.get("prompt") or "").strip()
                    if mat_txt and mat_txt not in stem_text:
                        stem_text = f"{mat_txt}\n\n{stem_text}".strip()
            elif kind == "multi":
                subs = raw.get("sub_questions") or []
                sub_lines = []
                for s_idx, sub in enumerate(subs, start=1):
                    if isinstance(sub, dict):
                        s_txt = (sub.get("stem_text") or "").strip()
                        if s_txt:
                            sub_lines.append(f"({s_idx}) {s_txt}")
                if sub_lines:
                    stem_text = f"{stem_text}\n" + "\n".join(sub_lines)

            norm_opts = []
            for opt in (raw.get("options") or []):
                if not isinstance(opt, dict):
                    continue
                lbl = str(opt.get("label") or "").strip().upper()
                txt = opt.get("text") if "text" in opt else (opt.get("content_text") or "")
                if lbl or str(txt).strip():
                    norm_opts.append({"label": lbl, "text": str(txt).strip()})

            answer_text = _normalize_ingest_answer(raw)
            analysis_text = str(raw.get("explanation") or "").strip()
            qtype = str(raw.get("qtype") or QuestionType.SINGLE_CHOICE)
            if qtype not in QuestionType.values:
                qtype = QuestionType.SINGLE_CHOICE

            diff_raw = raw.get("difficulty")
            try:
                diff_p = diff_to_p.get(int(diff_raw)) if diff_raw is not None else None
            except (TypeError, ValueError):
                diff_p = None

            exam_item = ExamItem.objects.create(
                paper=paper,
                seq=seq_idx,
                question_type=qtype,
                stem_text=stem_text,
                options=norm_opts,
                answer_text=answer_text,
                analysis_text=analysis_text,
                difficulty_p=diff_p,
                figure_layout=str(raw.get("figure_layout") or ""),
                source_ref={
                    "ingest_batch_id": batch.id,
                    "ingest_item_id": it.id,
                    "question_id": it.question_id,
                },
            )

            nid = raw.get("node_id")
            if nid and int(nid) in valid_nodes_map:
                ExamItemNode.objects.create(
                    item=exam_item,
                    knowledge_node_id=int(nid),
                    is_primary=True,
                )

            seen_assets: set[int] = set()
            fig_seq = 0
            for f in (raw.get("figures") or []):
                if not isinstance(f, dict) or not f.get("asset_id"):
                    continue
                aid = int(f["asset_id"])
                if aid in valid_asset_ids and aid not in seen_assets:
                    seen_assets.add(aid)
                    fig_seq += 1
                    ExamItemFigure.objects.create(
                        item=exam_item,
                        asset_id=aid,
                        seq=fig_seq,
                    )

        meta["enabled"] = True
        meta["course_id"] = int(course_id)
        meta["year"] = year_int
        meta["exam_type"] = exam_type
        meta["region"] = region
        meta["title"] = title
        meta["mode"] = str(meta.get("mode") or "BOTH")
        meta["backed_up_paper_id"] = paper.id
        batch.exam_meta = meta
        batch.save(update_fields=["exam_meta"])

        return {
            "paper_id": paper.id,
            "title": paper.title,
            "year": paper.year,
            "exam_type": paper.exam_type,
            "region": paper.region,
            "item_count": len(valid_items),
            "created": True,
            "already_backed_up": False,
        }


class ExamItemService:
    """卷内题目。"""

    # ══════════════════════════════════════════════════════════
    #  内部闸门
    # ══════════════════════════════════════════════════════════

    @staticmethod
    def _assert_seq_free(paper: ExamPaper, seq: int, exclude_pk: int | None = None) -> None:
        qs = paper.items.filter(seq=seq)
        if exclude_pk:
            qs = qs.exclude(pk=exclude_pk)
        if qs.exists():
            raise ZfError(
                ErrorCode.EXAM_ITEM_SEQ_CONFLICT,
                detail=f"第 {seq} 题已经有了，改题号或编辑那道题",
            )

    @staticmethod
    def _nodes_of_course(course_id: int, node_ids: Iterable[int]) -> list[KnowledgeNode]:
        """校验知识点都属于本课程。

        ★ 节点 `course` 可空（平台通用点）；空的放行——它不属于任何课程，
          也就不会被别的课程的画像算进去（热度榜按 paper.course 取数，
          平台点的题仍属于这门课）。
        """
        ids = [int(i) for i in node_ids]
        if not ids:
            return []
        nodes = list(KnowledgeNode.objects.filter(id__in=ids))
        found = {n.id for n in nodes}
        missing = set(ids) - found
        if missing:
            raise ZfError(
                ErrorCode.COMMON_NOT_FOUND,
                detail=f"知识点不存在：{sorted(missing)}",
            )
        wrong = [n.id for n in nodes if n.course_id and n.course_id != course_id]
        if wrong:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"这些知识点不属于本课程：{wrong}",
            )
        return nodes

    # ══════════════════════════════════════════════════════════
    #  写
    # ══════════════════════════════════════════════════════════

    @staticmethod
    @transaction.atomic
    def create(
        *,
        org_id: int,
        paper_id: int,
        seq: int,
        question_type: str,
        stem_text: str,
        options: list | None = None,
        answer_text: str = "",
        analysis_text: str = "",
        cognitive_level: str = "",
        difficulty_p=None,
        score=None,
        figure_layout: str = "",
        node_ids: Iterable[int] | None = None,
        primary_node_id: int | None = None,
        figure_asset_ids: Iterable[int] | None = None,
        source_ref: dict | None = None,
        is_exemplar: bool = False,
        exemplar_note: str = "",
    ) -> ExamItem:
        paper = ExamPaperService.must_get(org_id, paper_id)
        ExamItemService._assert_seq_free(paper, seq)
        if not str(stem_text).strip():
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="题干不能为空")

        nodes = ExamItemService._nodes_of_course(paper.course_id, node_ids or [])
        assets = _assets_or_400(org_id, figure_asset_ids or [])

        if primary_node_id and primary_node_id not in {n.id for n in nodes}:
            # ★ 主考点必须也在关联列表里，否则会出现「有个主考点但不在关联里」
            #   的状态，画像按关联查就看不到它——典型的静默丢数据。
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="主考点必须同时出现在知识点列表里",
            )

        from apps.common.constants import VALID_FIGURE_LAYOUTS
        if figure_layout not in VALID_FIGURE_LAYOUTS:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"不支持的 figure_layout：{figure_layout!r}",
            )

        item = ExamItem.objects.create(
            paper=paper, seq=seq, question_type=question_type,
            stem_text=stem_text, options=list(options or []),
            answer_text=answer_text, analysis_text=analysis_text,
            cognitive_level=cognitive_level or "",
            difficulty_p=difficulty_p, score=score,
            figure_layout=figure_layout,
            source_ref=dict(source_ref or {}),
            is_exemplar=bool(is_exemplar),
            exemplar_note=str(exemplar_note or "").strip()[:300],
        )
        ExamItemService._write_links(item, nodes, primary_node_id, assets)
        return item

    @staticmethod
    @transaction.atomic
    def update(*, org_id: int, item_id: int, **fields: Any) -> ExamItem:
        item = ExamItemService.must_get(org_id, item_id)
        paper = item.paper

        # ★ 三组关联字段的「没提」与「显式传空」是两件事：
        #   没提 = 别动我的关联；传 [] = 清空。所以先记「有没有提」再取值。
        has_nodes = "node_ids" in fields
        has_primary = "primary_node_id" in fields
        has_figures = "figure_asset_ids" in fields
        node_ids = fields.pop("node_ids", None)
        primary_node_id = fields.pop("primary_node_id", None)
        figure_asset_ids = fields.pop("figure_asset_ids", None)

        mutable = {
            "seq", "question_type", "stem_text", "options",
            "answer_text", "analysis_text", "cognitive_level",
            "difficulty_p", "score", "figure_layout", "source_ref",
            "is_exemplar", "exemplar_note",
        }
        unknown = set(fields) - mutable
        if unknown:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=f"不支持修改的字段：{sorted(unknown)}",
            )

        if "seq" in fields and int(fields["seq"]) != item.seq:
            ExamItemService._assert_seq_free(paper, int(fields["seq"]), exclude_pk=item.pk)

        if "stem_text" in fields and not str(fields["stem_text"]).strip():
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR, detail="题干不能为空")

        if "figure_layout" in fields:
            from apps.common.constants import VALID_FIGURE_LAYOUTS
            if fields["figure_layout"] not in VALID_FIGURE_LAYOUTS:
                raise ZfError(
                    ErrorCode.COMMON_VALIDATION_ERROR,
                    detail=f"不支持的 figure_layout：{fields['figure_layout']!r}",
                )

        for k, v in fields.items():
            setattr(item, k, v)
        item.save()

        if has_nodes or has_primary:
            if has_nodes:
                nodes = ExamItemService._nodes_of_course(paper.course_id, node_ids or [])
            else:
                nodes = [
                    link.knowledge_node
                    for link in item.node_links.select_related("knowledge_node")
                ]
            ids = {n.id for n in nodes}
            if has_primary:
                primary = primary_node_id
                # ★ 只有「显式点名的主考点不在这份列表里」才拒。
                if primary and primary not in ids:
                    raise ZfError(
                        ErrorCode.COMMON_VALIDATION_ERROR,
                        detail="主考点必须同时出现在知识点列表里",
                    )
            else:
                # 没提主考点：旧的那个还在列表里就留着，被移走了就自动清空。
                # ★ 这里**不报错**：老师把某个点从列表里删掉，是很正常的操作，
                #   不该被迫先跑一次「取消主考点」。
                old_primary = next(
                    (link.knowledge_node_id for link in item.node_links.all() if link.is_primary),
                    None,
                )
                primary = old_primary if old_primary in ids else None
            ExamItemService._write_links(item, nodes, primary, None)

        if has_figures:
            ExamItemService._write_links(
                item, None, None, _assets_or_400(org_id, figure_asset_ids or [])
            )

        return item

    @staticmethod
    @transaction.atomic
    def remove(*, org_id: int, item_id: int) -> None:
        item = ExamItemService.must_get(org_id, item_id)
        item.delete()

    @staticmethod
    @transaction.atomic
    def apply_ai_text(
        *,
        org_id: int,
        item_id: int,
        field: str,
        spans: list[dict],
        user=None,
    ) -> ExamItem:
        """采纳 AI 校对建议：改字段 + 留痕 + 记审计。

        ★★ 三件事必须在**同一个事务**里：改文本、写 `ai_applied`、写审计。
           少写一样都会留下「改了但查不出来是谁改的」或者
           「审计说有改动但文本没变」——两种都是事后无法复原的状态。

        ★ `ai_applied[field].before` 记的是**第一次**采纳前的原文，
          不是最后一次。理由：真题库要能回答「这道题录入时的原文是什么」，
          而不是「上一个人改之前是什么」——后者审计流水里有。
        """
        from .proofread import build_applied_text, now_iso, read_field, write_field

        item = ExamItemService.must_get(org_id, item_id)
        before = read_field(item, field)
        if not before.strip():
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="该字段为空，没有可采纳的内容",
            )

        after = build_applied_text(before, spans)
        if after == before:
            # ★ 无变化就不写审计：一条「改了什么也没改」的审计记录
            #   会让「某课程 AI 采纳率」这个指标永久偏高。
            return item

        write_field(item, field, after)

        applied = dict(item.ai_applied or {})
        prev = applied.get(field) if isinstance(applied.get(field), dict) else {}
        original = prev.get("before", before)

        glyph = sum(1 for s in spans if str(s.get("kind", "")).upper() == "GLYPH")
        content = len(spans) - glyph
        detail = "；".join(
            f"「{str(s.get('before'))[:30]}」→「{str(s.get('after'))[:30]}」"
            for s in spans[:8]
        )
        if len(spans) > 8:
            detail += f"…（共 {len(spans)} 条）"
        # ★★ `audit_log.reason` 是 `varchar(200)`，超长在 PG 上抛 DataError
        #   而不是静默截断 —— 但那时整个事务已经回滚，老师看到的是
        #   「采纳失败」，而真正的原因只是摘要写太长。
        #   主动截断，并把「还有多少条没写进摘要」留在尾巴上。
        reason = (
            f"采纳 {len(spans)} 条（字形 {glyph} / 内容 {content}）：{detail}"
        )[:200]

        audit = audit_log.record(
            AuditAction.EXAM_ITEM_AI_APPLY,
            item,
            getattr(user, "id", None),
            org_id=org_id,
            before={field: before},
            after={field: after},
            reason=reason,
            # ★ 不 strict：审计写不进去不该让老师的采纳操作失败
            #   （成绩修改才需要 strict，见 `audit/services.py` 的口径）。
        )

        applied[field] = {
            "before": original,
            "audit_id": getattr(audit, "id", None),
            "count": len(spans),
            "at": now_iso(),
        }
        item.ai_applied = applied
        item.save()
        return item

    @staticmethod
    def _write_links(item: ExamItem, nodes, primary_node_id, assets) -> None:
        """重写关联。`None` 表示「这组不动」。"""
        if nodes is not None:
            item.node_links.all().delete()
            for n in nodes:
                item.node_links.create(
                    knowledge_node=n, is_primary=(n.id == primary_node_id),
                )
        if assets is not None:
            item.figure_links.all().delete()
            for a in assets:
                item.figure_links.create(asset=a)

    @staticmethod
    def must_get(org_id: int, item_id: int) -> ExamItem:
        item = (
            ExamItem.objects.for_org(org_id)
            .select_related("paper")
            .filter(pk=item_id)
            .first()
        )
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="真题题目不存在")
        return item


class ExamSpecService:
    """命题规范。"""

    @staticmethod
    def get(*, org_id: int, course_id: int) -> dict[str, Any]:
        """取规范；没配过就返回默认 6 条（`is_default=True`）。

        ★ 返回默认而不是空对象：老师打开页面看到空规则会以为功能坏了，
          而「默认 6 条」本身就是 24 号文档认可的起点。
        """
        _course_or_404(org_id, course_id)
        spec = (
            ExamSpec.objects.for_org(org_id)
            .filter(course_id=course_id)
            .select_related("updated_by")
            .first()
        )
        if spec is None or not spec.rules:
            return {
                "course_id": course_id,
                "rules": DEFAULT_SPEC_RULES,
                "is_default": True,
                "derived_from": {},
                "updated_at": None,
                "updated_by": None,
            }
        return {
            "course_id": course_id,
            "rules": spec.rules,
            # ★ `is_default` 判的是「内容还等于系统默认」，不是「有没有落行」：
            #   前端拿它显示「尚未按本校调整」。若只判有没有行，老师点了
            #   「恢复默认」之后这个标记会消失，看着像已经改过了。
            "is_default": spec.rules == DEFAULT_SPEC_RULES,
            "derived_from": spec.derived_from,
            "updated_at": spec.updated_at,
            "updated_by": spec.updated_by.real_name if spec.updated_by else "",
        }

    @staticmethod
    @transaction.atomic
    def upsert(
        *, org_id: int, course_id: int, rules: dict, user=None,
        derived_from: dict | None = None,
    ) -> dict[str, Any]:
        if not isinstance(rules, dict) or not rules:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="规则不能为空 —— 想恢复默认请显式提交默认值，或用 reset",
            )
        _course_or_404(org_id, course_id)
        spec = ExamSpec.objects.for_org(org_id).filter(course_id=course_id).first()
        if spec is None:
            spec = ExamSpec.objects.create(
                org_id=org_id, course_id=course_id, rules=rules,
                derived_from=derived_from or {}, updated_by=user,
            )
        else:
            spec.rules = rules
            if derived_from is not None:
                spec.derived_from = derived_from
            spec.updated_by = user
            spec.save()
        return ExamSpecService.get(org_id=org_id, course_id=course_id)

    @staticmethod
    @transaction.atomic
    def reset(*, org_id: int, course_id: int, user=None) -> dict[str, Any]:
        """恢复默认 6 条。★ 单独一个动作，因为「提交空 dict」有歧义。"""
        _course_or_404(org_id, course_id)
        spec = ExamSpec.objects.for_org(org_id).filter(course_id=course_id).first()
        if spec is None:
            spec = ExamSpec.objects.create(
                org_id=org_id, course_id=course_id, rules=DEFAULT_SPEC_RULES,
                updated_by=user,
            )
        else:
            spec.rules = DEFAULT_SPEC_RULES
            spec.updated_by = user
            spec.save()
        return ExamSpecService.get(org_id=org_id, course_id=course_id)


# ══════════════════════════════════════════════════════════════
#  小工具
# ══════════════════════════════════════════════════════════════


    @staticmethod
    @transaction.atomic
    def derive_from_papers(
        *,
        org_id: int,
        course_id: int,
        apply: bool = False,
        user=None,
    ) -> dict[str, Any]:
        """从课程内已校对真题（verified=True）统计并反推命题规范。"""
        import copy
        from collections import Counter

        _course_or_404(org_id, course_id)
        items = list(
            ExamItem.objects.for_org(org_id)
            .filter(paper__course_id=course_id, paper__verified=True)
            .select_related("paper")
        )
        paper_ids = {it.paper_id for it in items}
        total = len(items)
        exemplar_count = sum(1 for it in items if it.is_exemplar)

        type_dist = Counter(it.question_type for it in items)
        level_dist = Counter(it.cognitive_level for it in items if it.cognitive_level)
        fig_item_ids = set(
            ExamItemFigure.objects.filter(item__in=items).values_list("item_id", flat=True)
        )
        with_figure = len(fig_item_ids)
        figure_ratio = round(with_figure / total, 4) if total else 0.0

        stem_lengths = [len((it.stem_text or "").strip()) for it in items if (it.stem_text or "").strip()]
        avg_stem_chars = round(sum(stem_lengths) / len(stem_lengths)) if stem_lengths else 0
        p90_stem_chars = (
            sorted(stem_lengths)[min(len(stem_lengths) - 1, int(len(stem_lengths) * 0.9))]
            if stem_lengths else 120
        )

        opt_counts = [
            len(it.options)
            for it in items
            if it.question_type in (QuestionType.SINGLE_CHOICE, QuestionType.MULTIPLE_CHOICE)
            and isinstance(it.options, list) and len(it.options) >= 2
        ]
        most_common_opt_count = Counter(opt_counts).most_common(1)[0][0] if opt_counts else 4

        top_level = level_dist.most_common(1)[0][0] if level_dist else "APPLY"

        current_spec = ExamSpecService.get(org_id=org_id, course_id=course_id)
        suggested_rules = copy.deepcopy(current_spec["rules"] or DEFAULT_SPEC_RULES)
        if total > 0:
            choice_key = "single_choice" if "single_choice" in suggested_rules else "choice"
            choice_cfg = dict(suggested_rules.get(choice_key) or {})
            choice_cfg["option_count"] = int(most_common_opt_count)
            suggested_rules[choice_key] = choice_cfg

            stem_cfg = dict(suggested_rules.get("stem") or {})
            stem_cfg["max_chars"] = max(60, min(300, int(p90_stem_chars)))
            suggested_rules["stem"] = stem_cfg

            suggested_rules["cognitive_default"] = top_level

        stats = {
            "paper_count": len(paper_ids),
            "item_count": total,
            "exemplar_count": exemplar_count,
            "type_distribution": dict(type_dist),
            "cognitive_distribution": dict(level_dist),
            "with_figure_count": with_figure,
            "figure_ratio": figure_ratio,
            "avg_stem_chars": avg_stem_chars,
            "p90_stem_chars": p90_stem_chars,
            "option_count_mode": most_common_opt_count,
            "top_cognitive_level": top_level,
        }

        if apply and total > 0:
            saved = ExamSpecService.upsert(
                org_id=org_id,
                course_id=course_id,
                rules=suggested_rules,
                derived_from=stats,
                user=user,
            )
            return {
                "course_id": course_id,
                "applied": True,
                "stats": stats,
                "suggested_rules": saved["rules"],
                "spec": saved,
            }

        return {
            "course_id": course_id,
            "applied": False,
            "stats": stats,
            "suggested_rules": suggested_rules,
            "spec": current_spec,
        }


def _asset_or_400(org_id: int, asset_id: int) -> Asset:
    asset = Asset.objects.for_org(org_id).filter(pk=asset_id).first()
    if asset is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="图片资源不存在")
    return asset


def _assets_or_400(org_id: int, asset_ids: Iterable[int]) -> list[Asset]:
    ids = [int(i) for i in asset_ids]
    if not ids:
        return []
    assets = list(Asset.objects.for_org(org_id).filter(pk__in=ids))
    if len(assets) != len(set(ids)):
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="有图片资源不存在或不属于本校")
    return assets


# ══════════════════════════════════════════════════════════════
#  7. 整卷校对（P1-3）
# ══════════════════════════════════════════════════════════════

#: 单次整卷最多扫多少个**非空**字段。
#:
#: ★★ 为什么必须有上限，而且必须是「超了就拒绝」而不是「悄悄截断」：
#:
#:   整卷校对是**逐字段扣积分**的（一个字段 = 一次模型调用 = 一次 `hold`）。
#:   一套 50 题的卷子扫下来是几百次调用，而界面上的「整卷校对」只是一个按钮 ——
#:   老师看不到它背后是多少次扣费。误点一次的代价全落在学校账上。
#:
#:   而截断是更坏的选择：界面会显示「校对完成，发现 3 处」，
#:   老师以为整卷都扫过了，实际上后 10 题一个字没看 ——
#:   他会据此把卷子标成「已人工校对」（`verified=True`），
#:   那个标记会直接进考点画像。宁可弹一句「这套卷 260 个字段，超过单次上限 200」。
#:
#: ★ 余额不足**不是**由这个上限兜的（见 `run()` 里的 `aborted`）：
#:   上限管的是「一次别扫太多」，余额管的是「扫到一半没钱了」。
#:   两件事都要有出口，缺一个就会出现「跑到一半停住、原因不明」。
MAX_FIELDS_PER_RUN = 200

#: 校对顺序：先题干（老师最关心），再选项，最后答案与解析。
#:
#: ★ 顺序有意义：字段多到接近上限时，先扫的是更重要的。
_FIELD_ORDER = {"stem": 0, "answer": 2, "analysis": 3}


class ExamProofreadService:
    """整卷批量校对与建议管理。"""

    @staticmethod
    def field_plan(paper: ExamPaper) -> list[dict[str, Any]]:
        """列出这套卷要扫的字段（**只判空，不读全文**）。

        返回 `[{"item": ExamItem, "fields": ["stem", "option:A", ...]}]`，
        空字段直接不出现 —— 让空字段占掉上限是一种浪费：
        一套只录了题干的卷子（25 个字段）会被算成 125 个。
        """
        from .proofread import OPTION_PREFIX

        plan: list[dict[str, Any]] = []
        for item in paper.items.all():
            fields: list[str] = []
            for name in ("stem", "answer", "analysis"):
                if str(getattr(item, f"{name}_text", "") or "").strip():
                    fields.append(name)
            for row in (item.options or []):
                if (isinstance(row, dict)
                        and str(row.get("label") or "").strip()
                        and str(row.get("text") or "").strip()):
                    fields.append(f"{OPTION_PREFIX}{row['label']}")
            fields.sort(key=lambda f: _FIELD_ORDER.get(f, 1))
            if fields:
                plan.append({"item": item, "fields": fields})
        return plan

    @staticmethod
    def count_fields(paper: ExamPaper) -> int:
        """要扫的字段总数（调度前用来填 `TaskRun.total`）。"""
        return sum(len(p["fields"]) for p in ExamProofreadService.field_plan(paper))

    @staticmethod
    def latest_run_id(paper: ExamPaper) -> int:
        """这套卷最近一次批量校对的 run_id（0 = 从没跑过）。

        ★ 列表默认只看最新一批。旧批次留在库里可查（历史与采纳率都要它），
          但不进界面 —— 否则老师重新校一遍之后，界面会同时出现
          「旧的 8 条 + 新的 8 条」，几乎每条都是重复的。
        """
        from django.db.models import Max

        return (
            ExamProofreadSuggestion.objects
            .filter(paper=paper)
            .aggregate(v=Max("run_id"))["v"] or 0
        )

    @staticmethod
    def run(
        *,
        org_id: int,
        paper_id: int,
        operator_id: int | None = None,
        run_id: int | None = None,
    ) -> dict[str, Any]:
        """扫描整卷、把建议落库。**不改任何原文。**

        `run_id` 传了才推进 `TaskRun` 进度；`None` 表示纯算不记账
        （与 `ai.generation.generate_questions` 同一约定）。
        """
        from .proofread import field_label, proofread

        paper = ExamPaperService.must_get(org_id, paper_id)
        plan = ExamProofreadService.field_plan(paper)
        total = sum(len(p["fields"]) for p in plan)

        if total == 0:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail="这套卷还没有可校对的内容（题干、选项、答案、解析都是空的）",
            )
        if total > MAX_FIELDS_PER_RUN:
            raise ZfError(
                ErrorCode.COMMON_VALIDATION_ERROR,
                detail=(
                    f"这套卷有 {total} 个字段要扫，超过单次上限 "
                    f"{MAX_FIELDS_PER_RUN}。请分卷录入或先只录重点题"
                ),
            )

        summary: dict[str, Any] = {
            "paper_id": paper.id,
            "title": paper.title,
            "item_total": len(plan),
            "fields_total": total,
            "fields_done": 0,
            "fields_failed": 0,
            "fields_unavailable": 0,
            "fields_truncated": 0,
            "fields_skipped": 0,
            "aborted": "",
            "aborted_reason": "",
            "suggestion_count": 0,
            "glyph": 0,
            "content": 0,
            "items_hit": 0,
            "cost_yuan": 0.0,
            "failed": [],
            "dropped": {},
            "top": [],
        }
        hit_items: set[int] = set()
        batch: list[ExamProofreadSuggestion] = []
        #: 非空 = 整卷被**中止**（不是「跑完了但有失败」）。
        #: 目前只有一种中止原因：积分余额不足。
        aborted = ""

        for entry in plan:
            item = entry["item"]
            for field in entry["fields"]:
                try:
                    res = proofread(
                        org_id=org_id, item=item, field=field,
                        operator_id=operator_id,
                    )
                except ZfError as exc:
                    # ★ 属性名是 `zf_code`，不是 `code`。
                    #   `ZfError` 继承 DRF 的 `APIException`，那个类上只有
                    #   `status_code` / `default_code`，没有 `code` ——
                    #   写成 `exc.code` 会当场 `AttributeError`（单测抓到过一次），
                    #   在本模块里表现为整个请求 500。
                    #   ★ 更该记的是：这种「凭印象写属性名」如果不当场炸，
                    #     就会变成「余额不足被当成普通失败」，整卷继续往后试。
                    if exc.zf_code == ErrorCode.AI_CREDIT_INSUFFICIENT:
                        # ★★ 余额不足必须**立即中止**，不能继续试后面的字段。
                        #
                        #   一次整卷校对 = 每个字段一次模型调用，每次都要扣积分。
                        #   继续试的后果是：一套 125 个字段的卷子会失败 125 次，
                        #   每次都要走一遍「锁账户 → 查余额 → 抛异常 → 回滚」，
                        #   耗时几十秒，而老师看到的是一行「125 个字段出错」——
                        #   真正的原因被埋在最后。
                        #
                        #   ★ 更要紧的是：**部分字段成功之后才没钱**时，
                        #     前半套卷花了钱、后半套没校，老师拿到半套建议；
                        #     立即中止能让「扫到第几个」这个数说准，
                        #     而不是让他以为整卷都扫过了。
                        aborted = str(exc)[:200]
                        summary["fields_failed"] += 1
                        if len(summary["failed"]) < 20:
                            summary["failed"].append({
                                "item_id": item.id, "seq": item.seq,
                                "field": field, "error": aborted,
                            })
                        _bump_progress(run_id, ok=False)
                        break

                    # ★ 其它单字段失败不中断整卷：一道题的某个选项可能已经被
                    #   删掉（`read_field` 报「没有选项 C」），
                    #   那不该让其余 39 道题一条建议都拿不到。
                    summary["fields_failed"] += 1
                    if len(summary["failed"]) < 20:
                        summary["failed"].append({
                            "item_id": item.id, "seq": item.seq,
                            "field": field, "error": str(exc)[:200],
                        })
                    _bump_progress(run_id, ok=False)
                    continue
                except Exception as exc:  # noqa: BLE001
                    # ★ 模型/网关/解析任何一处炸了都归到这里。
                    #   不写 `logger.exception` 会把栈丢了，排障时只剩「失败了 3 个字段」。
                    logger.exception(
                        "整卷校对单字段异常 paper=%s item=%s field=%s",
                        paper.id, item.id, field,
                    )
                    summary["fields_failed"] += 1
                    if len(summary["failed"]) < 20:
                        summary["failed"].append({
                            "item_id": item.id, "seq": item.seq,
                            "field": field,
                            "error": f"{type(exc).__name__}: {exc}"[:200],
                        })
                    _bump_progress(run_id, ok=False)
                    continue

                summary["cost_yuan"] += float(res.get("cost_yuan") or 0.0)
                if res.get("truncated"):
                    summary["fields_truncated"] += 1

                if res.get("status") != "OK":
                    # ★ 校对不可用（模型挂了/路由无候选）不是「没有错误」。
                    #   单独计数，界面上要能说「这套卷有 12 个字段没校成」，
                    #   而不是让老师以为「扫过了、没问题」。
                    summary["fields_unavailable"] += 1
                    _bump_progress(run_id, ok=False)
                    continue

                # ★★ `fields_done` 只数**成功且可用**的字段，位置必须在这里：
                #   三个计数要满足 `done + failed + unavailable == total`。
                #   放到 status 检查之前，UNAVAILABLE 会被算进 done，
                #   于是「3 个字段、2 个校完、1 个不可用」显示成「3 个都校完了」——
                #   而界面正是拿 `fields_done / fields_total` 算进度的。
                summary["fields_done"] += 1

                for key, val in (res.get("dropped") or {}).items():
                    if val:
                        summary["dropped"][key] = (
                            summary["dropped"].get(key, 0) + val)

                spans = res.get("spans") or []
                if spans:
                    hit_items.add(item.id)
                for span in spans:
                    batch.append(ExamProofreadSuggestion(
                        org_id=org_id,
                        paper_id=paper.id,
                        item_id=item.id,
                        run_id=int(run_id or 0),
                        field=field,
                        char_start=int(span["start"]),
                        char_end=int(span["end"]),
                        before_text=str(span["before"]),
                        after_text=str(span["after"]),
                        kind=str(span.get("kind") or "CONTENT"),
                        reason=str(span.get("reason") or "")[:200],
                        confidence=Decimal(str(round(float(span.get("confidence") or 0), 3))),
                    ))
                    summary["suggestion_count"] += 1
                    if str(span.get("kind")) == "GLYPH":
                        summary["glyph"] += 1
                    else:
                        summary["content"] += 1
                    if len(summary["top"]) < 20:
                        summary["top"].append({
                            "item_id": item.id, "seq": item.seq,
                            "field": field, "field_label": field_label(field),
                            "before": str(span["before"])[:40],
                            "after": str(span["after"])[:40],
                            "kind": span.get("kind"),
                        })
                _bump_progress(run_id, ok=True)

            if aborted:
                # 外层也要跳：`break` 只出了内层（字段）循环
                break

        if batch:
            # ★ `ignore_conflicts` 兜住唯一约束 `(run_id, item, field, char_start)`：
            #   同一个任务被人工重新触发时会产出完全相同的行，
            #   不带它整批 `bulk_create` 会 IntegrityError 全崩 ——
            #   而前面的模型调用已经花了钱。
            ExamProofreadSuggestion.objects.bulk_create(
                batch, ignore_conflicts=True, batch_size=200)

        summary["items_hit"] = len(hit_items)
        summary["cost_yuan"] = round(summary["cost_yuan"], 4)
        # ★ 三项之外剩下的就是**根本没机会跑**的字段数。
        #   中止时必须把它报出来：`done=10 / total=125` 与
        #   「10 个成功、115 个失败」是两件事，前者是「没钱了」，
        #   后者会被读成「115 个字段都是坏的」。
        summary["fields_skipped"] = max(
            0,
            total - summary["fields_done"] - summary["fields_failed"]
            - summary["fields_unavailable"],
        )
        if aborted:
            summary["aborted"] = "CREDIT"
            summary["aborted_reason"] = aborted
        return summary

    # ── 查询与处理 ──

    @staticmethod
    def must_get(org_id: int, suggestion_id: int) -> ExamProofreadSuggestion:
        row = ExamProofreadSuggestion.objects.filter(
            org_id=org_id, pk=suggestion_id).first()
        if row is None:
            raise ZfError(
                ErrorCode.COMMON_NOT_FOUND, detail="这条校对建议不存在")
        return row

    @staticmethod
    def list_for_paper(
        *, org_id: int, paper_id: int, status: str = "",
        run_id: int | None = None,
    ) -> dict[str, Any]:
        """按题分组返回建议。

        ★ 默认只看**最新一批**（`run_id=None` 时取 `latest_run_id`）。
          传 `run_id=0` 才是「不看批次、全部」。

        ★ 每条现算 `is_stale`：拿 `before_text` 与原文 `[char_start,char_end)`
          逐字比。不是存状态 —— 存了就会出现「状态说待处理、其实早失效」的错位，
          而老师点了采纳才收到 409，等于白点一次。
        """
        from .proofread import field_label, read_field

        paper = ExamPaperService.must_get(org_id, paper_id)
        target_run = (
            ExamProofreadService.latest_run_id(paper)
            if run_id is None else int(run_id)
        )
        qs = ExamProofreadSuggestion.objects.filter(
            org_id=org_id, paper=paper)
        if target_run:
            qs = qs.filter(run_id=target_run)
        if status:
            qs = qs.filter(status=status)
        qs = qs.order_by("item__seq", "char_start")

        # 同一道题的字段文本只读一次（一道题 5 条建议不必读 5 遍原文）
        items = {it.id: it for it in paper.items.all()}
        rows: list[dict[str, Any]] = []
        grouped: dict[int, dict[str, Any]] = {}
        for sug in qs:
            item = items.get(sug.item_id)
            if item is None:
                # 题目被删了（建议没跟着删是因为软删不级联）→ 跳过
                continue
            try:
                current = read_field(item, sug.field)
            except ZfError:
                current = ""
            is_stale = current[sug.char_start:sug.char_end] != sug.before_text
            row = {
                "id": sug.id,
                "item_id": sug.item_id,
                "seq": item.seq,
                "field": sug.field,
                "field_label": field_label(sug.field),
                "start": sug.char_start,
                "end": sug.char_end,
                "before": sug.before_text,
                "after": sug.after_text,
                "kind": sug.kind,
                "reason": sug.reason,
                "confidence": float(sug.confidence or 0),
                "status": sug.status,
                "is_stale": is_stale,
            }
            rows.append(row)
            bucket = grouped.setdefault(sug.item_id, {
                "item_id": sug.item_id, "seq": item.seq,
                "stem": (item.stem_text or "")[:60], "suggestions": [],
            })
            bucket["suggestions"].append(row)

        return {
            "paper_id": paper.id,
            "title": paper.title,
            "run_id": target_run,
            "total": len(rows),
            "pending": sum(1 for r in rows if r["status"] == "PENDING"),
            "glyph": sum(1 for r in rows if r["kind"] == "GLYPH"),
            "content": sum(1 for r in rows if r["kind"] == "CONTENT"),
            "stale": sum(1 for r in rows if r["is_stale"]),
            "items": list(grouped.values()),
        }

    @staticmethod
    @transaction.atomic
    def adopt(*, org_id: int, suggestion_id: int, user=None) -> dict[str, Any]:
        """采纳一条建议：改原文 + 留痕 + 审计 + 建议置 `ADOPTED`。

        ★★ 内部复用 `ExamItemService.apply_ai_text`，**不自己写字段**：
          那两道闸门（过期 409、受保护 token 400）与审计格式
          必须只有一份实现。这里再写一遍，迟早在某一次改动里分叉，
          而分叉的表现是「单字段采纳会拦，整卷采纳不拦」——
          后者改的正是真题原文。
        """
        sug = ExamProofreadService.must_get(org_id, suggestion_id)

        if sug.status == ExamSuggestionStatus.ADOPTED:
            # ★ 幂等：重复点击不再改原文、不再记一条审计。
            #   不这样做的后果是 `ai_applied.before` 会被第二次调用覆盖成
            #   「已改过的文本」，真题的原文就永久丢了。
            return {
                "suggestion_id": sug.id,
                "item_id": sug.item_id,
                "status": sug.status,
                "already": True,
            }

        span = {
            "start": sug.char_start,
            "end": sug.char_end,
            "before": sug.before_text,
            "after": sug.after_text,
            "kind": sug.kind,
        }
        item = ExamItemService.apply_ai_text(
            org_id=org_id, item_id=sug.item_id, field=sug.field,
            spans=[span], user=user,
        )

        sug.status = ExamSuggestionStatus.ADOPTED
        sug.save(update_fields=["status", "updated_at"])

        return {
            "suggestion_id": sug.id,
            "item_id": item.id,
            "field": sug.field,
            "status": sug.status,
            "text": _current_field_text(item, sug.field),
            "already": False,
        }

    @staticmethod
    def ignore(*, org_id: int, suggestion_id: int) -> dict[str, Any]:
        """忽略一条建议。★ 只改状态，**不动原文、不记审计**。

        ★ 为什么不记审计：忽略意味着「原文不变」，而审计的用途是
          「谁改了原文」。给忽略也记一条，会让 `EXAM.ITEM_AI_APPLY`
          这个动作名变成「老师点过按钮」的意思，采纳率就没法算了。
        """
        sug = ExamProofreadService.must_get(org_id, suggestion_id)
        if sug.status != ExamSuggestionStatus.IGNORED:
            sug.status = ExamSuggestionStatus.IGNORED
            sug.save(update_fields=["status", "updated_at"])
        return {"suggestion_id": sug.id, "status": sug.status}


def _current_field_text(item: ExamItem, field: str) -> str:
    from .proofread import read_field

    try:
        return read_field(item, field)
    except ZfError:
        return ""


def _bump_progress(run_id: int | None, *, ok: bool) -> None:
    """推一格进度。`run_id is None` 时什么都不做（纯算模式）。"""
    if not run_id:
        return
    from apps.common import task_runs

    task_runs.bump(run_id, ok=ok)
