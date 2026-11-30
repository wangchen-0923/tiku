"""造批次 D/E 的演示数据（幂等、可重复跑）。

★★ 只建**自己的**演示数据，并且都带固定前缀与 `stem_hash` 标记：

    · 题面上有 `【DE-A】` / `【DE-B】` 前缀，肉眼可辨；
    · `stem_hash = sha256("de-demo:" + 标记)`，重跑时先按它找，找到就复用；
    · **不**按标题模糊匹配、**不**删除任何既有实体 —— 那样会在
      「别人也用了同样标题」时清掉真实数据。

产物（写进 `.cache/de_demo.json` 供截图脚本读）：

    {
      "teacher_id": …,
      "pending_public_id": …,    # 待审的公共题（截审核队列用）
      "rejected_public_id": …,   # 已驳回的公共题（截「我的共享」用）
      "reject_reason": "…"
    }

运行：

    python scripts/prepare_de_flow.py
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\scripts")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from apps.accounts.models import Role, User  # noqa: E402
from apps.common.exceptions import ZfError  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    Question,
    QuestionBankKind,
    QuestionStatus,
)
from apps.questionbank.services import QuestionBankService  # noqa: E402

ORG_ID = 1
MARK_A = "【DE-A】齿轮传动的传动比怎么算"
MARK_B = "【DE-B】轴承代号 6208 里 2 表示什么"
REJECT_REASON = "题干里的「传动比」应写成「传动比 i」，且缺少单位说明；解析也不完整，请补齐后再提交。"


def _hash(mark: str) -> str:
    return hashlib.sha256(f"de-demo:{mark}".encode()).hexdigest()


def _ensure_question(teacher: User, mark: str, bank) -> Question:
    """按 `stem_hash` 找，找不到才建 —— 幂等，且不会碰别人的题。"""
    h = _hash(mark)
    # ★ 必须限定私有库：公共副本是**同一道题的拷贝**，`stem_hash` 一样。
    #   不限定的话 `.first()` 会按 `-id` 取到副本，后面 submit_to_public
    #   会报「该题在公共库中」—— 而报错信息里那个 id 与原题只差 1，
    #   极容易被误读成「题重复了」。
    q = (
        Question.objects.all_orgs()
        .filter(stem_hash=h, bank__kind=QuestionBankKind.PRIVATE)
        .order_by("id")
        .first()
    )
    if q is not None:
        return q
    q = Question.objects.create(
        org_id=ORG_ID, bank=bank, type="SHORT_ANSWER",
        stem_text=mark, stem_html=f"<p>{mark}</p>", stem_hash=h,
        status=QuestionStatus.DRAFT, created_by_id=teacher.pk,
    )
    print(f"新建演示题 #{q.pk}：{mark}")
    return q


def _attach_context(q: Question, teacher: User) -> None:
    """给演示题挂上课程 / 任务 / 知识点。

    ★ 不挂的话审核队列里「课程 —、知识点 无」—— 图能看，但读起来像
      「这道题还没做完」，容易被当成功能缺口。
    """
    from apps.knowledge.models import KnowledgeNode
    from apps.questionbank.models import QuestionKnowledge

    if QuestionKnowledge.objects.filter(question_id=q.pk).exists():
        return
    node = (
        KnowledgeNode.objects.filter(
            course__created_by_id=teacher.pk, deleted_at__isnull=True
        )
        .select_related("task", "task__chapter", "course")
        .order_by("task__chapter_id", "task_id", "id")
        .first()
    )
    if node is None:
        print("（教师没有自己的课程树，演示题不挂知识点）")
        return
    task = node.task if node.task_id else None
    Question.objects.filter(pk=q.pk).update(
        course_id=node.course_id,
        task_id=node.task_id,
        subject=node.course.name[:40] if node.course_id else "",
    )
    QuestionKnowledge.objects.create(
        org_id=ORG_ID, question_id=q.pk, knowledge_node_id=node.pk,
        is_primary=True, source="TEACHER", weight=1.0,
    )
    print(f"演示题 #{q.pk} 挂上知识点 {node.code}（{task.name if task else '—'}）")


def _ensure_public(teacher: User, q: Question) -> int:
    """提交到公共库并返回公共副本 id（已有副本就复用，不重复提交）。"""
    existing = (
        Question.objects.all_orgs()
        .filter(
            bank__kind=QuestionBankKind.PUBLIC,
            source_ref__submitted_from_question_id=q.pk,
            status__in=[
                QuestionStatus.PENDING_REVIEW,
                QuestionStatus.APPROVED,
                QuestionStatus.REJECTED,
            ],
        )
        .order_by("-id")
        .first()
    )
    if existing is not None:
        # ★ 旧副本提交时原题还没挂知识点（`source_node_codes` 为空），
        #   这份副本在界面上就永远显示「知识点 无」。补挂之后再提交一次，
        #   旧副本下架（ARCHIVED）而不是物理删 —— 公共库的留痕要能查。
        codes = (existing.source_ref or {}).get("source_node_codes") or []
        if not codes:
            from apps.questionbank.models import QuestionKnowledge

            # 默认 manager 已按软删过滤（若该模型带 `deleted_at`）
            now_has = QuestionKnowledge.objects.filter(question_id=q.pk).exists()
            if now_has:
                # ★ 物理删掉而不是置 ARCHIVED：这份副本是本脚本自己造的、
                #   且已被新副本取代。留着会让「我的共享」的「已下架」页签
                #   出现两条演示残渣，读起来像「教师自己下架了题」。
                #   真实业务里的下架仍然走 `ARCHIVED`，这条只针对演示数据。
                Question.objects.filter(pk=existing.pk).delete()
                print(f"旧公共副本 #{existing.pk} 已删除（提交时没有知识点）")
            else:
                return existing.pk
        else:
            return existing.pk
    out = QuestionBankService.submit_to_public(
        org_id=ORG_ID, question_id=q.pk, operator=teacher, note="演示：单元小测备选",
    )
    print(f"提交公共库：本校 #{q.pk} → 公共 #{out['public_question_id']}")
    return int(out["public_question_id"])


def main() -> int:
    teacher = (
        User._base_manager.filter(
            role=Role.TEACHER, org_id=ORG_ID, deleted_at__isnull=True
        ).order_by("id").first()
    )
    admin = (
        User._base_manager.filter(
            role=Role.ORG_ADMIN, org_id=ORG_ID, deleted_at__isnull=True
        ).order_by("id").first()
    )
    if teacher is None or admin is None:
        print("✗ 需要 1 个教师 + 1 个机构管理员（org=1）")
        return 1

    bank = QuestionBankService.ensure_default_private(ORG_ID, created_by_id=teacher.pk)

    # ── A：保持待审（截审核队列）──
    qa = _ensure_question(teacher, MARK_A, bank)
    _attach_context(qa, teacher)
    pub_a = _ensure_public(teacher, qa)
    pa = Question.objects.all_orgs().get(pk=pub_a)
    if pa.status != QuestionStatus.PENDING_REVIEW:
        # 上一轮截图把它审过了。★ 重新拉回待审，让整条流程可以反复演示：
        #   否则第二次跑截图时队列是空的，「审核 → 通过 → 出队列」这段
        #   会变成「什么都没发生」。
        Question.objects.filter(pk=pub_a).update(
            status=QuestionStatus.PENDING_REVIEW,
            reviewed_at=None, reviewed_by=None,
        )
        print(f"公共题 #{pub_a} 重置为待审（原 {pa.status}）")
    print(f"待审公共题：#{pub_a}（状态 {Question.objects.all_orgs().get(pk=pub_a).status}）")

    # ── B：提交后驳回（截「我的共享」的驳回理由）──
    qb = _ensure_question(teacher, MARK_B, bank)
    _attach_context(qb, teacher)
    pub_b = _ensure_public(teacher, qb)
    pb = Question.objects.all_orgs().get(pk=pub_b)
    if pb.status != QuestionStatus.REJECTED:
        if pb.status != QuestionStatus.PENDING_REVIEW:
            Question.objects.filter(pk=pub_b).update(
                status=QuestionStatus.PENDING_REVIEW,
                reviewed_at=None, reviewed_by=None,
            )
        try:
            QuestionBankService.review_public(
                question_id=pub_b, action="REJECT",
                operator=admin, reason=REJECT_REASON,
            )
            print(f"公共题 #{pub_b} 已驳回（理由 {len(REJECT_REASON)} 字）")
        except ZfError as exc:
            print(f"✗ 驳回失败：{exc}")
            return 1
    else:
        print(f"公共题 #{pub_b} 已是驳回状态（复用）")

    # ── 积分配置演示的对象：每次重置为「跟随角色默认」 ──
    #   ★ 截图脚本会先打开它的「积分」弹窗拍「跟随默认」态。
    #     上一轮截图把它存成了 200，不重置的话第一张就拍成「固定额度」，
    #     两张图的叙事正好反过来。
    from apps.billing import services as billing_services

    quota_user = (
        User._base_manager.filter(
            username="e2e-teacher-180545", org_id=ORG_ID,
            deleted_at__isnull=True,
        ).first()
        or teacher
    )
    billing_services.set_monthly_quota(
        org_id=ORG_ID, user_id=quota_user.pk, quota=None,
    )
    print(f"积分演示对象：{quota_user.username}（配额已重置为按角色默认）")

    # ── 记 id ──
    cache = Path(r"D:\tiku\.cache\de_demo.json")
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({
        "teacher_id": teacher.pk,
        "teacher_username": teacher.username,
        "pending_public_id": pub_a,
        "rejected_public_id": pub_b,
        "reject_reason": REJECT_REASON,
        "quota_target_username": quota_user.username,
        "quota_target_user_id": quota_user.pk,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写 {cache}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
