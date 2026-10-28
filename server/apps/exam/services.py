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

from typing import Any, Iterable

from django.db import transaction

from apps.audit.models import AuditAction
from apps.audit.services import audit_log
from apps.common.exceptions import ErrorCode, ZfError
from apps.knowledge.models import Course, KnowledgeNode
from apps.media.models import Asset

from .models import DEFAULT_SPEC_RULES, ExamItem, ExamPaper, ExamSpec


def _course_or_404(org_id: int, course_id: int) -> Course:
    course = Course.objects.for_org(org_id).filter(pk=course_id).first()
    if course is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="课程不存在")
    return course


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
        return ExamPaper.objects.create(
            org_id=org_id, course_id=course_id, title=title,
            exam_type=exam_type, year=year, region=region,
            item_count=item_count, total_score=total_score,
            source_file_id=source_file_id,
            source_batch_id=source_batch_id, note=note,
        )

    @staticmethod
    @transaction.atomic
    def update(*, org_id: int, paper_id: int, **fields: Any) -> ExamPaper:
        paper = ExamPaperService.must_get(org_id, paper_id)

        mutable = {
            "title", "exam_type", "year", "region",
            "item_count", "total_score", "source_file_id",
            "source_batch_id", "note",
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
        node_ids: Iterable[int] | None = None,
        primary_node_id: int | None = None,
        figure_asset_ids: Iterable[int] | None = None,
        source_ref: dict | None = None,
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

        item = ExamItem.objects.create(
            paper=paper, seq=seq, question_type=question_type,
            stem_text=stem_text, options=list(options or []),
            answer_text=answer_text, analysis_text=analysis_text,
            cognitive_level=cognitive_level or "",
            difficulty_p=difficulty_p, score=score,
            source_ref=dict(source_ref or {}),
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
            "difficulty_p", "score", "source_ref",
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
