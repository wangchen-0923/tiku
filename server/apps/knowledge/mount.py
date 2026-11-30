"""公共课程库 → 个人课程的**分级挂载**（批次 B · B4 / 决策 D4）。

★★ 定稿是「**复制副本**」，不是引用：

   挂载后教师得到的是一棵**自己的**树（`created_by=自己`、`kind=PERSONAL`），
   之后公共库更新不会自动同步 —— 这是刻意接受的代价（D4）。
   引用方案（只存关系）会让覆盖统计、组卷取数、删除保护全部要按
   「两份来源」重写，一处漏改就串数据；而数据量只有
   465 个知识点 / 1871 条条目，复制的成本可以忽略。

★★ 三条必须守住的规则（每条都对应一个会静默出错的地方）：

  1. **编码重编**。复制到个人树下时 `code` 必须按**目标课程**的编码重生成，
     否则会撞 `uq_*_org_code_owner`（`(机构, 编码, 创建人)` 唯一）。
     而撞了之后的报错是 `IntegrityError` → 500，不是「提示编码重复」。

  2. **层级闭包**。选了知识点就必须把它所属的任务/章一起建出来，
     否则会出现「有节点没父级」的孤儿 —— 组卷按章过滤时它永远抽不到，
     而列表里看着好好的。

  3. **条目一起复制**。知识库条目是 AI 生题的**依据**；只复制节点不复制条目，
     教师挂载完打开知识点会看到「一条依据都没有」，
     AI 生题全部 `KB_INSUFFICIENT` —— 他会以为系统坏了。

★ 幂等：`target=NEW` 时，若该用户已经挂载过同一门源课，
  直接返回那门课并标 `already_mounted=True`，**不再复制第二份**。
  重复点击「挂载」按钮不该产生两棵一样的树。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from django.db import transaction

from apps.common.exceptions import ErrorCode, ZfError
from apps.knowledge.models import (
    Chapter,
    Course,
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeNode,
    KnowledgeReviewStatus,
    KnowledgeScope,
    Task,
)
from apps.knowledge.services import KnowledgeCodeService, KnowledgeTreeService

#: 条目复制的来源类型：与手工录入区分开，便于以后「检查更新」识别
MOUNT_SOURCE_TYPE = "MOUNT"


@dataclass
class MountStats:
    """挂载结果。★ 前端要拿它显示「复制了 6 个项目 / 23 个任务 / 44 个知识点」。"""

    course_id: int
    course_name: str
    already_mounted: bool = False
    chapters: int = 0
    tasks: int = 0
    nodes: int = 0
    entries: int = 0
    skipped_chapters: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "course_id": self.course_id,
            "course_name": self.course_name,
            "already_mounted": self.already_mounted,
            "chapters": self.chapters,
            "tasks": self.tasks,
            "nodes": self.nodes,
            "entries": self.entries,
            "skipped_chapters": self.skipped_chapters,
        }


def _unique_course_code(org_id: int, base: str, user) -> str:
    """给个人课程找一个不撞的唯一编码。

    ★ 编码唯一性是 `(机构, 编码, 创建人)`（批次 B 改过了）。
      所以判断「撞没撞」必须带 `created_by` —— 只按机构查会把
      「别人的同名课」误判成冲突，然后给教师的课加一个没必要的后缀。
    """
    base = (base or "KC").strip().upper()
    if not Course.objects.for_org(org_id).filter(
            code=base, created_by=user).exists():
        return base
    stem = f"{base}U{user.pk}"
    if not Course.objects.for_org(org_id).filter(
            code=stem, created_by=user).exists():
        return stem
    i = 1
    while Course.objects.for_org(org_id).filter(
            code=f"{stem}_{i}", created_by=user).exists():
        i += 1
    return f"{stem}_{i}"


def _resolve_selection(
    org_id: int, source_course_id: int,
    chapter_ids: list[int] | None,
    task_ids: list[int] | None,
    node_ids: list[int] | None,
) -> tuple[set[int], set[int], set[int]]:
    """把「勾了哪些」解析成完整闭包：`(章集合, 任务集合, 节点集合)`。

    ★ 规则（与前端勾选框的行为一致）：
      · 勾了**章**  → 该章下所有任务与知识点；
      · 勾了**任务** → 该任务下所有知识点（并带上它的章）；
      · 勾了**知识点** → 只复制这颗（并带上它的任务与章，作为容器）。
    """
    sel_ch: set[int] = set(int(x) for x in (chapter_ids or []))
    sel_task: set[int] = set(int(x) for x in (task_ids or []))
    sel_node: set[int] = set(int(x) for x in (node_ids or []))

    # 校验这些 id 都属于源课程（★ 不收别门课的 id，否则能借挂载把他人的树拖进来）
    if sel_ch:
        ok = set(Chapter.objects.for_org(org_id).filter(
            pk__in=sel_ch, course_id=source_course_id
        ).values_list("id", flat=True))
        if ok != sel_ch:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="有章不属于该公共课程")
    if sel_task:
        ok = set(Task.objects.for_org(org_id).filter(
            pk__in=sel_task, course_id=source_course_id
        ).values_list("id", flat=True))
        if ok != sel_task:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="有任务不属于该公共课程")
    if sel_node:
        ok = set(KnowledgeNode.objects.for_org(org_id).filter(
            pk__in=sel_node, course_id=source_course_id
        ).values_list("id", flat=True))
        if ok != sel_node:
            raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                          detail="有知识点不属于该公共课程")

    # 整门课（三样都没给）
    if not (sel_ch or sel_task or sel_node):
        all_ch = set(Chapter.objects.for_org(org_id).filter(
            course_id=source_course_id).values_list("id", flat=True))
        all_task = set(Task.objects.for_org(org_id).filter(
            course_id=source_course_id).values_list("id", flat=True))
        all_node = set(KnowledgeNode.objects.for_org(org_id).filter(
            course_id=source_course_id).values_list("id", flat=True))
        return all_ch, all_task, all_node

    # 章 → 其下全部任务与节点
    if sel_ch:
        sel_task |= set(Task.objects.for_org(org_id).filter(
            chapter_id__in=sel_ch).values_list("id", flat=True))
    # 任务 → 其下全部节点
    if sel_task:
        sel_node |= set(KnowledgeNode.objects.for_org(org_id).filter(
            task_id__in=sel_task).values_list("id", flat=True))

    # 节点/任务 → 反推章与任务（容器闭包）
    node_rows = list(KnowledgeNode.objects.for_org(org_id).filter(
        id__in=sel_node).values_list("id", "task_id", "task__chapter_id"))
    for _nid, tid, chid in node_rows:
        if tid:
            sel_task.add(tid)
        if chid:
            sel_ch.add(chid)

    # 任务 → 章
    if sel_task:
        sel_ch |= set(Task.objects.for_org(org_id).filter(
            id__in=sel_task).values_list("chapter_id", flat=True))

    return sel_ch, sel_task, sel_node


@transaction.atomic
def mount_public_course(
    *,
    org_id: int,
    source_course_id: int,
    user,
    target: str | int = "NEW",
    new_course: dict[str, Any] | None = None,
    chapter_ids: list[int] | None = None,
    task_ids: list[int] | None = None,
    node_ids: list[int] | None = None,
) -> MountStats:
    """把公共课程（可只选部分层级）复制到自己的课程下。"""
    src = Course.objects.for_org(org_id).filter(
        pk=source_course_id,
        kind=KnowledgeScope.PUBLIC,
        review_status=KnowledgeReviewStatus.APPROVED,
    ).first()
    if src is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND,
                      detail="公共课程不存在或未通过审核")

    sel_ch, sel_task, sel_node = _resolve_selection(
        org_id, src.pk, chapter_ids, task_ids, node_ids)

    # ── 目标课程 ──
    created_course = False
    if str(target).upper() == "NEW":
        # ★ 幂等：这门源课已经挂过 → 直接返回，不再复制第二份
        existing = Course.objects.for_org(org_id).filter(
            created_by=user,
            source_id=src.pk,
            kind=KnowledgeScope.PERSONAL,
            deleted_at__isnull=True,
        ).order_by("id").first()
        if existing is not None:
            return MountStats(course_id=existing.id,
                              course_name=existing.name,
                              already_mounted=True)

        info = dict(new_course or {})
        name = (info.get("name") or f"{src.name}（我的）").strip()
        code = _unique_course_code(
            org_id, info.get("code") or src.code, user)
        dst = KnowledgeTreeService.create_course(
            org_id=org_id,
            name=name,
            code=code,
            major_id=src.major_id,
            grade_band=src.grade_band,
            level=src.level,
            textbook=dict(src.textbook or {}),
            total_hours=src.total_hours,
            style_config=dict(src.style_config or {}),
            created_by=user,
            kind=KnowledgeScope.PERSONAL,
            source_id=src.pk,
            source_name=src.name,
        )
        created_course = True
    else:
        dst = Course.objects.for_org(org_id).filter(
            pk=int(target), deleted_at__isnull=True).first()
        if dst is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="目标课程不存在")
        if dst.created_by_id != user.pk:
            raise ZfError(ErrorCode.AUTH_FORBIDDEN,
                          detail="只能把公共课程挂载到自己创建的课程里")

    return copy_tree(
        org_id=org_id, src=src, dst=dst, owner_user=user,
        sel_ch=sel_ch, sel_task=sel_task, sel_node=sel_node,
    )


def copy_tree(
    *,
    org_id: int,
    src: Course,
    dst: Course,
    owner_user,
    sel_ch: set[int],
    sel_task: set[int],
    sel_node: set[int],
) -> MountStats:
    """把源课程选中的章/任务/知识点（含知识库条目）复制进目标课程。

    ★ 挂载（教师自己挂）与发布（审核通过后复制到公共库）共用这一份，
      两者只有「目标课程归谁」不同。分两份写的话，
      一定会出现「挂载复制了条目、发布没复制」这种半成品。

    ★ `owner_user` 是新数据的归属人：
      · 挂载 → 教师本人；
      · 发布 → 平台管理员（因为它进入公共库，不属于提交者）。
    """
    stats = MountStats(course_id=dst.id, course_name=dst.name)

    # ── 章：接在目标课程已有章号之后，编码按目标课程重编 ──
    next_ch_seq = (Chapter.objects.for_org(org_id).filter(course_id=dst.id)
                   .order_by("-seq").values_list("seq", flat=True).first() or 0) + 1

    ch_map: dict[int, Chapter] = {}
    for src_ch in Chapter.objects.for_org(org_id).filter(
            id__in=sel_ch).order_by("seq", "id"):
        # ★ 挂到已有课程时按「同名章」判重：重复挂载同一章不该出现两个「项目一」
        dup = Chapter.objects.for_org(org_id).filter(
            course_id=dst.id, name=src_ch.name).first()
        if dup is not None:
            ch_map[src_ch.id] = dup
            stats.skipped_chapters.append(src_ch.name)
            continue

        seq = next_ch_seq
        next_ch_seq += 1
        new_ch = Chapter.objects.create(
            org_id=org_id,
            course=dst,
            created_by=owner_user,
            kind=dst.kind,
            subject=dst.code,
            grade_band=dst.grade_band,
            seq=seq,
            name=src_ch.name,
            part_seq=src_ch.part_seq,
            part_name=src_ch.part_name,
            # ★ 编码重编（源章号 → 目标章号），否则会撞唯一约束
            code=KnowledgeCodeService.chapter_code(dst.code, seq),
            sort_order=src_ch.sort_order,
            textbook=src_ch.textbook,
            volume=src_ch.volume,
            status="ACTIVE",
        )
        ch_map[src_ch.id] = new_ch
        stats.chapters += 1

    # ── 任务 ──
    task_map: dict[int, Task] = {}
    for src_t in Task.objects.for_org(org_id).filter(
            id__in=sel_task).select_related("chapter").order_by(
            "chapter__seq", "seq", "id"):
        dst_ch = ch_map.get(src_t.chapter_id)
        if dst_ch is None:
            # 章没被选中（理论上闭包保证不会发生；防一手脏数据）
            continue
        dup = Task.objects.for_org(org_id).filter(
            chapter_id=dst_ch.id, name=src_t.name).first()
        if dup is not None:
            task_map[src_t.id] = dup
            continue

        next_seq = (Task.objects.for_org(org_id).filter(chapter_id=dst_ch.id)
                    .order_by("-seq").values_list("seq", flat=True).first() or 0) + 1
        new_t = Task.objects.create(
            org_id=org_id,
            course=dst,
            chapter=dst_ch,
            created_by=owner_user,
            kind=dst.kind,
            seq=next_seq,
            name=src_t.name,
            code=KnowledgeCodeService.task_code(
                dst.code, dst_ch.seq, next_seq),
            objectives=list(src_t.objectives or []),
            is_practical=src_t.is_practical,
            sort_order=src_t.sort_order,
            status="ACTIVE",
        )
        task_map[src_t.id] = new_t
        stats.tasks += 1

    # ── 知识点 ──
    node_map: dict[int, KnowledgeNode] = {}
    for src_n in KnowledgeNode.objects.for_org(org_id).filter(
            id__in=sel_node).select_related("task").order_by("sort_order", "id"):
        dst_t = task_map.get(src_n.task_id) if src_n.task_id else None
        if dst_t is None:
            continue
        dup = KnowledgeNode.objects.for_org(org_id).filter(
            task_id=dst_t.id, name=src_n.name).first()
        if dup is not None:
            node_map[src_n.id] = dup
            continue

        next_seq = (KnowledgeNode.objects.for_org(org_id)
                    .filter(task_id=dst_t.id).order_by("-sort_order")
                    .values_list("sort_order", flat=True).first() or 0) + 1
        new_n = KnowledgeNode.objects.create(
            org_id=org_id,
            course=dst,
            task=dst_t,
            created_by=owner_user,
            kind=dst.kind,
            subject=dst.code,
            grade_band=dst.grade_band,
            name=src_n.name,
            code=KnowledgeCodeService.node_code(
                dst.code, dst_t.chapter.seq, dst_t.seq, next_seq),
            seq_in_task=src_n.seq_in_task,
            sort_order=next_seq,
            exam_weight=src_n.exam_weight,
            level=src_n.level or 4,
            status="ACTIVE",
        )
        node_map[src_n.id] = new_n
        stats.nodes += 1

        # 任务↔知识点主归属
        KnowledgeTreeService.link_task_node(
            org_id=org_id, task_id=dst_t.id, node_id=new_n.id,
            seq_in_task=src_n.seq_in_task, is_primary=True,
        )

    # ── 知识库条目：**必须一起复制**（见模块头第 3 条）──
    stats.entries = _copy_entries(
        org_id=org_id, dst=dst, user=owner_user,
        sel_node=sel_node, node_map=node_map, ch_map=ch_map,
    )
    return stats


def _copy_entries(*, org_id, dst, user, sel_node, node_map, ch_map) -> int:
    """复制选中知识点上的知识库条目。

    ★ 一条源条目可能挂多个知识点（`KnowledgeEntryNode` 多对多）。
      这里按**源条目**为单位复制一份，再挂到它对应的所有新节点上 ——
      而不是按「节点×条目」逐对复制，否则同一条内容会在库里出现 N 份。
    """
    if not node_map:
        return 0

    links = list(
        KnowledgeEntryNode.objects.for_org(org_id)
        .filter(node_id__in=list(node_map.keys()))
        .select_related("entry")
        .values("entry_id", "node_id", "weight", "source")
    )
    if not links:
        return 0

    by_entry: dict[int, list[dict]] = {}
    for row in links:
        by_entry.setdefault(row["entry_id"], []).append(row)

    src_entries = {
        e.id: e for e in KnowledgeEntry.objects.for_org(org_id)
        .filter(id__in=list(by_entry.keys()))
    }

    created = 0
    for entry_id, rows in by_entry.items():
        src_e = src_entries.get(entry_id)
        if src_e is None:
            continue
        new_nodes = [node_map[r["node_id"]] for r in rows
                     if r["node_id"] in node_map]
        if not new_nodes:
            continue

        # 条目归属：挂到新节点所在的任务/章
        dst_task = new_nodes[0].task
        new_e = KnowledgeEntry.objects.create(
            org_id=org_id,
            course=dst,
            chapter=ch_map.get(src_e.chapter_id) if src_e.chapter_id else
                    (dst_task.chapter if dst_task else None),
            title=src_e.title,
            content=src_e.content,
            entry_type=src_e.entry_type,
            # ★ 用 `MOUNT` 而不是沿用源类型：
            #   「检查更新」要能识别出「这条是挂载复制来的」，
            #   而不是把它当成教师手工录入的内容。
            source_type=MOUNT_SOURCE_TYPE,
            source_ref=f"mount:{src_e.id}",
            created_by_id=user.pk,
        )
        created += 1
        for n in new_nodes:
            KnowledgeEntryNode.objects.get_or_create(
                org_id=org_id, entry=new_e, node=n,
                defaults={"weight": 1.0, "source": "TEACHER"},
            )
    return created


# ══════════════════════════════════════════════════════════════
#  提交共享与审核（B5）
# ══════════════════════════════════════════════════════════════
#
#  ★★ 与题库的 `submit_to_public` / `review_public` **完全同构**：
#
#     提交 = 把自己的课标成 `PENDING`（原地不动，教师继续用）；
#     通过 = **另建一份公共副本**（`kind=PUBLIC`、归平台管理员），
#            原课永远留在教师名下。
#
#     为什么不在原地改 `kind`：教师的课是他的工作台（组卷、题目都指向它的
#     知识点 id）。把它变成公共课，等于让「他改一下自己的课」影响全校，
#     而且之后他再编辑就等于在改公共资源 —— 这正是要避免的。


@transaction.atomic
def submit_course_to_public(*, org_id: int, course_id: int, user) -> Course:
    """把**自己的**个人课程提交到公共库审核。"""
    from django.utils import timezone

    c = Course.objects.for_org(org_id).filter(
        pk=course_id, deleted_at__isnull=True).first()
    if c is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="课程不存在")
    if c.created_by_id != user.pk:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN,
                      detail="只能提交自己创建的课程")
    if c.kind != KnowledgeScope.PERSONAL:
        raise ZfError(
            ErrorCode.COMMON_INVALID_STATE_TRANSITION,
            detail="这门课已在公共课程库中，不需要再次提交",
            extra={"current": c.kind},
        )
    if c.review_status == KnowledgeReviewStatus.PENDING:
        # ★ 幂等：重复提交不报错，但也别把 `submitted_at` 刷新成「刚提交」，
        #   否则审核队列里永远显示「刚刚」。
        return c

    c.review_status = KnowledgeReviewStatus.PENDING
    c.submitted_at = timezone.now()
    c.review_note = ""
    c.save(update_fields=["review_status", "submitted_at", "review_note",
                          "updated_at"])
    return c


def _public_copy_of(org_id: int, source_course_id: int):
    """这门个人课已经发布出去的公共副本（没有则 `None`）。"""
    return Course.objects.for_org(org_id).filter(
        kind=KnowledgeScope.PUBLIC,
        source_id=source_course_id,
        review_status=KnowledgeReviewStatus.APPROVED,
        deleted_at__isnull=True,
    ).first()


@transaction.atomic
def review_course_public(*, org_id, course_id, reviewer,
                         approve: bool, note: str = "") -> dict[str, Any]:
    """审核（通过/驳回）。

    - 通过：复制一份公共副本，原课标记 `APPROVED`；
    - 驳回：只改状态，原课仍归教师，可修改后再提交。

    ★★ 幂等必须放在**状态校验之前**（2026-11-22 实测踩到）：

      原来写成「不是 PENDING → 抛『这门课不在待审核状态』」，
      而通过之后状态就是 `APPROVED` —— 于是「再点一次通过」
      得到的是一句 400，而不是「已发布过，这是那份副本」。

      这不是理论问题：审核队列是**并发界面**，
      两个管理员同时点、或前端重试一次、或审核完没刷新页面又点一下，
      第二次都会撞在这里。管理员看到红字会去查「到底发布成功没有」，
      而实际上第一次已经成功了 —— 并且那份公共副本已经建出来了。
    """
    from django.utils import timezone

    src = Course.objects.for_org(org_id).filter(
        pk=course_id, deleted_at__isnull=True).first()
    if src is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="课程不存在")
    if src.kind != KnowledgeScope.PERSONAL:
        raise ZfError(
            ErrorCode.COMMON_INVALID_STATE_TRANSITION,
            detail="这门课不在待审核状态",
            extra={"kind": src.kind, "review_status": src.review_status},
        )

    now = timezone.now()

    if src.review_status != KnowledgeReviewStatus.PENDING:
        # 已通过 + 公共副本在 → 幂等返回那一份
        if approve and src.review_status == KnowledgeReviewStatus.APPROVED:
            dup = _public_copy_of(org_id, src.pk)
            if dup is not None:
                return {"approved": True, "course_id": src.pk,
                        "public_course_id": dup.pk, "already_published": True}
        raise ZfError(
            ErrorCode.COMMON_INVALID_STATE_TRANSITION,
            detail="这门课不在待审核状态",
            extra={"kind": src.kind, "review_status": src.review_status},
        )

    if not approve:
        src.review_status = KnowledgeReviewStatus.REJECTED
        src.review_note = (note or "未通过审核")[:500]
        src.reviewed_at = now
        src.save(update_fields=["review_status", "review_note", "reviewed_at",
                                "updated_at"])
        return {"approved": False, "course_id": src.pk,
                "review_note": src.review_note}

    # ── 通过：先建公共副本，再复制整棵树 ──
    # ★ 这里仍要查一次：状态是 PENDING，但公共副本可能**已经存在**
    #   （上一轮通过 → 教师改完重新提交 → 再通过）。此时不该再建第二份。
    dup = _public_copy_of(org_id, src.pk)
    if dup is not None:
        src.review_status = KnowledgeReviewStatus.APPROVED
        src.reviewed_at = now
        src.review_note = ""
        src.save(update_fields=["review_status", "reviewed_at",
                                "review_note", "updated_at"])
        return {"approved": True, "course_id": src.pk,
                "public_course_id": dup.pk, "already_published": True}

    pub = KnowledgeTreeService.create_course(
        org_id=org_id,
        name=src.name,
        # ★ 公共库的编码唯一性同样按 (机构, 编码, 创建人)；
        #   审核人是平台管理员，与他已有的教材课重名时自动加后缀。
        code=_unique_course_code(org_id, src.code, reviewer),
        major_id=src.major_id,
        grade_band=src.grade_band,
        level=src.level,
        textbook=dict(src.textbook or {}),
        total_hours=src.total_hours,
        style_config=dict(src.style_config or {}),
        created_by=reviewer,
        kind=KnowledgeScope.PUBLIC,
        source_id=src.pk,
        source_name=src.name,
    )
    pub.review_status = KnowledgeReviewStatus.APPROVED
    pub.reviewed_at = now
    pub.save(update_fields=["review_status", "reviewed_at", "updated_at"])

    all_ch = set(Chapter.objects.for_org(org_id).filter(
        course_id=src.pk).values_list("id", flat=True))
    all_task = set(Task.objects.for_org(org_id).filter(
        course_id=src.pk).values_list("id", flat=True))
    all_node = set(KnowledgeNode.objects.for_org(org_id).filter(
        course_id=src.pk).values_list("id", flat=True))

    stats = copy_tree(
        org_id=org_id, src=src, dst=pub, owner_user=reviewer,
        sel_ch=all_ch, sel_task=all_task, sel_node=all_node,
    )

    src.review_status = KnowledgeReviewStatus.APPROVED
    src.reviewed_at = now
    src.review_note = ""
    src.save(update_fields=["review_status", "reviewed_at", "review_note",
                            "updated_at"])

    return {
        "approved": True,
        "course_id": src.pk,
        "public_course_id": pub.pk,
        "chapters": stats.chapters,
        "tasks": stats.tasks,
        "nodes": stats.nodes,
        "entries": stats.entries,
    }


def pending_review_qs(org_id: int):
    """待审核队列（平台管理员看本校；系统管理员看全部）。"""
    return Course.objects.filter(
        kind=KnowledgeScope.PERSONAL,
        review_status=KnowledgeReviewStatus.PENDING,
        deleted_at__isnull=True,
    ).filter(org_id=org_id).order_by("submitted_at", "id")
