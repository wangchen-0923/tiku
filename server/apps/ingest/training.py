"""切题训练（P6）：判定 → 错误画像 → 提示词草稿 → 回放 → 发布。

★★ 为什么需要这一层（不是「再做一个统计页」）

    不同学校 / 不同学科的卷面版式差别极大：栏数、大题标题写法、选项排列、
    图注习惯。一次性调好的规则与提示词，换一所学校就不准。而「不准」目前
    是**没有信号**的 —— 老师在校对页把切错的题改成对的，这个动作只改
    `IngestItem` 的内容，不留任何「哪一类错误」的痕迹。于是下次同样的卷子
    还会错，且没人知道为什么。

    这条链要做到的是：**把老师的每一次修正变成一份可回放、可归因的证据**。

      · 判定落 `AIFeedback`（既有表，不新建平行表）
      · 原因用 `FeedbackReason`（一份枚举，前后端共用）
      · 草稿是 `AIPromptTemplate` 的**新版本 DRAFT**，ACTIVE 一个字段不动
      · 发布前必须回放对比，达不到提升就不许发布

★★ 三条不许松的口径

    1. **草稿里的每一句都要能指回样本**。所以「按原因写一句处置要求」用的是
       `REASON_GUIDE` 里的**常量文案**，代码只负责把命中次数与支持样本 id
       填进去。**不调模型来"提炼"一段漂亮话** —— 那样无法复核，
       而且模型会写出「本机构卷面题组较多，需注意」这种放之四海皆准的空话。

    2. **指标不许靠"预期"凑**。回放的三列数字只有一种来源：用草稿模板
       真跑一遍切题，与老师给出的 ground truth 比。没有真模型时
       回放直接判 `unavailable` 并**禁止发布** ——
       「没有数据」和「有提升」必须长得不一样。

    3. **平台默认模板（`org=None`）永不被改写**。A 校的卷面版式不能拿去
       改 B 校的模板，更不能改平台默认。草稿永远落在**触发它的那个机构**。

★★ 与「靠时间窗口回填」的界限

    训练页的 `AIFeedback.ai_call_log` **一律为空**。原因不是省事：
    `AICallLog` 上没有 `business_type/business_id` 列（它记的是「一次调用」，
    不记「这次调用属于哪个批次」），要按批次找只能靠 `created_at` 时间窗，
    而那正是 `PITFALLS` 里点名批评的「靠时间窗口回填」。
    切题还可能根本没调 AI（纯规则通道），那时连调用都不存在。
    宁可留空，也不猜。
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from typing import Any, Iterable

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from apps.ai.models import (
    AIFeedback,
    AIFeedbackAction,
    AIFeedbackSource,
    AIPromptTemplate,
    AITask,
    FeedbackReason,
    PromptTemplateStatus,
)

logger = logging.getLogger(__name__)

#: 训练反馈在 `AIFeedback.business_type` 上的取值。
#:
#: ★ 用 `ingest_item` 而不是 `ingest`：`business_id` 必须指向**一个具体对象**，
#:   `IngestItem.id` 是唯一的、可回查的。写 `ingest` + `batch_id` 会让
#:   「这道题被判过没有」无法判定（一个批次 51 题共用一个 id）。
TRAIN_BUSINESS_TYPE = "ingest_item"

#: 生成草稿所需的最少修正样本数。
#:
#: ★ 为什么是 5 不是 1 或 3：
#:   · 1 条修正 = 一次偶发失误，提炼出来是「这一份卷子这一题」的特例，
#:     写进提示词等于过拟合一份卷子；
#:   · 3 条（9.6 里「同类错误 ≥3 次算规则缺陷」的门槛）是**判定规则缺陷**的
#:     门槛，不是**改提示词**的门槛 —— 规则缺陷该人工改代码，不是改提示词；
#:   · 5 条时通常已覆盖 2 类以上原因，够写出「哪类错误占多数」，
#:     也够从每类里挑出 2 条做 few_shot。
MIN_FIXES_FOR_DRAFT = 5

#: 回放用的 golden set 大小（本机构最近 N 个已判定批次）。
GOLDEN_BATCHES = 5

#: 草稿 few_shot 的条数上限（每类原因最多 2 条）。
FEW_SHOT_PER_REASON = 2
FEW_SHOT_MAX = 6

#: few_shot 里每条示例最多取几行原文。
#: ★ 有上限不是怕贵：few_shot 是**系统性提示词**，塞进去一段 40 行的卷面
#:   会把「版式要求」淹掉，模型开始照抄那一份卷子的具体题目。
FEW_SHOT_LINES = 8

#: 每类原因的**处置要求**（写进草稿 system_prompt 的唯一文案来源）。
#:
#: ★★ 这些句子不是"生成"的，是人写的常量。理由见模块 docstring 第 1 条。
#:   每一条对应 P1/P3 已经落地的具体判据 —— 提示词要跟规则说同一件事，
#:   否则模型与规则会互相拆台（规则切好的题被模型合并回去）。
REASON_GUIDE: dict[str, str] = {
    FeedbackReason.MISSED: (
        "题块漏切：卷面上确有独立题号与可作答内容，但没有被切出来。"
        "请按题号逐条核对全文，宁可多检查一遍，也不要因为版式疏密忽略一题。"
    ),
    FeedbackReason.OVER_SPLIT: (
        "一题被切成多块：同一题号下的题干与选项被拆进不同题块。"
        "**一个题号只能对应一个题块**，直到下一个题号出现为止。"
    ),
    FeedbackReason.OVER_CUT: (
        "非题内容被切成题：页码、页眉页脚、装饰线、表头、说明性旁注"
        "都不是题目。一个题块必须包含题号与可作答内容，否则不产出。"
    ),
    FeedbackReason.BOUNDARY: (
        "边界带上了相邻题：题块末尾混入了下一题的行。"
        "**题块必须在下一个题号出现处结束**，不要把下一题的题干或选项吞进来。"
    ),
    FeedbackReason.TYPE: (
        "题型判错：以**该题所属大题标题**为第一判据"
        "（是非/判断、填空、选择、计算、分析），不要只按选项数量猜。"
        "大题标题没有写清时再退回按选项结构判断。"
    ),
    FeedbackReason.GROUP: (
        "题组未识别：出现「识读……第 N 题～M 题」这类**共用材料声明**时，"
        "材料本身单独成一个题组，其下小题不要各自编序号"
        "（小节序号另记，题号留空由父题号推导）。"
    ),
    FeedbackReason.CAPTION: (
        "图注与表标题进了题干：「第 N 题图」「附表 N …」这类图注、表标题"
        "不是题干内容，必须从题干里剥离，题干只保留卷面上学生要读的正文。"
    ),
    FeedbackReason.FIGURE_ATTACH: (
        "配图挂载点判错：图挂在了错误的位置（该挂选项的挂成了题干图，"
        "或反之）。判挂载点时以**图与选项/题干的空间关系**为准："
        "图在某一选项行旁边就挂那个选项，图在题干正文旁才挂 STEM。"
        "★ 一个挂载点只能挂一张图；拿不准时挂 MATERIAL 让老师来分，"
        "不要凭猜测硬挂到某个选项上。"
    ),
    FeedbackReason.OTHER: (
        "其它情况：按老师在样本里给出的补充说明处理，"
        "不要把这条具体要求推广到其它版式。"
    ),
}


# ══════════════════════════════════════════════════════════════
#  枚举下发（前端只读接口，不自己写一份）
# ══════════════════════════════════════════════════════════════


def reasons() -> list[dict[str, str]]:
    """原因枚举。★ 前端**必须**从这个接口取，不许自己硬编码一份。

    前后端各写一份的表现不是报错，而是「前端提交 `OVER_SPLIT`、后端只有
    `MULTI_CUT`」→ 聚合数字少一截，页面上看不出来。
    """
    return [
        {"value": v, "label": str(lbl), "guide": REASON_GUIDE.get(v, "")}
        for v, lbl in FeedbackReason.choices
    ]


# ══════════════════════════════════════════════════════════════
#  样本与判定
# ══════════════════════════════════════════════════════════════


def _batch_label(batch) -> str:
    """批次的显示名。★ 文件名在 `parse_log` 里，可能没有。"""
    log = batch.parse_log or {}
    return str(log.get("filename") or f"批次 #{batch.id}")


def _judged_map(org_id: int, item_ids: Iterable[int]) -> dict[int, AIFeedback]:
    """取这些题**各自最新**的一条训练判定。

    ★ 为什么取最新而不是全取：老师可以改主意（先判「修正」，看清楚后
      改成「对」）。按条数聚合会把同一次修正算两遍，命中率被拉低。
      以最后一次为准，与「人工判定优先」一致。
    """
    out: dict[int, AIFeedback] = {}
    qs = (
        AIFeedback.objects.for_org(org_id)
        .filter(business_type=TRAIN_BUSINESS_TYPE,
                business_id__in=list(item_ids))
        .order_by("business_id", "-id")
    )
    for fb in qs:
        out.setdefault(int(fb.business_id), fb)
    return out


def samples(org_id: int, *, reason: str = "", limit: int = 50) -> list[dict]:
    """左侧样本列表：本机构可训练的批次 + 判定进度 + 命中率。

    `reason` 非空时只返回「含该类原因修正」的批次
    （对应 §9.5「Top 原因可点，点了筛出对应样本」）。
    """
    from apps.ingest.models import IngestBatch, IngestItem

    qs = (
        IngestBatch.objects.for_org(org_id)
        # ★ 只列 BANK：MANUAL 批次没有 `IngestItem`（框选直接落真题），
        #   列进来会显示「0 题」且永远无法判定。
        .filter(purpose="BANK")
        .order_by("-id")[:limit]
    )
    batches = list(qs)
    if not batches:
        return []

    ids = [b.id for b in batches]
    counts = {
        r["batch_id"]: r["n"]
        for r in IngestItem.objects.for_org(org_id)
        .filter(batch_id__in=ids)
        .values("batch_id")
        .annotate(n=Count("id"))
    }
    item_ids = list(
        IngestItem.objects.for_org(org_id)
        .filter(batch_id__in=ids).values_list("id", flat=True)
    )
    judged = _judged_map(org_id, item_ids)

    # 批次 → 已判定题
    item_batch = dict(
        IngestItem.objects.for_org(org_id)
        .filter(batch_id__in=ids).values_list("id", "batch_id")
    )

    stats: dict[int, dict[str, int]] = {
        b.id: {"judged": 0, "ok": 0, "fix": 0, "reason_hit": 0} for b in batches
    }
    for item_id, fb in judged.items():
        bid = item_batch.get(item_id)
        if bid is None:
            continue
        st = stats[bid]
        st["judged"] += 1
        if fb.action == AIFeedbackAction.ACCEPTED:
            st["ok"] += 1
        else:
            st["fix"] += 1
            if reason and fb.reason == reason:
                st["reason_hit"] += 1

    out: list[dict] = []
    for b in batches:
        st = stats[b.id]
        total = int(counts.get(b.id, 0))
        if reason and st["reason_hit"] == 0:
            continue
        out.append({
            "batch_id": b.id,
            "label": _batch_label(b),
            "status": b.status,
            "pages": int((b.parse_log or {}).get("pages") or 0),
            "item_count": total,
            "judged": st["judged"],
            "fixed": st["fix"],
            # ★ 命中率的分母是**已判定**题，不是全部题。
            #   用全部题当分母会让「刚判定 3 题、全对」显示成 6%，
            #   老师会以为切题很差。
            "hit_rate": (round(st["ok"] / st["judged"], 4)
                         if st["judged"] else None),
        })
    return out


def batch_items(batch) -> list[dict]:
    """中间栏：这一批的切题结果（每题一块）+ 已有判定。"""
    from apps.ingest.models import IngestItem

    items = list(
        IngestItem.objects.filter(batch=batch).order_by("seq")
    )
    judged = _judged_map(batch.org_id, [it.id for it in items])
    out: list[dict] = []
    for it in items:
        r = it.raw_segment or {}
        fb = judged.get(it.id)
        lo, hi = _range_of(r)
        out.append({
            "item_id": it.id,
            "seq": it.seq,
            "printed_seq": r.get("printed_seq"),
            "kind": r.get("kind") or "single",
            "qtype": r.get("qtype") or "",
            "group_title": r.get("group_title") or "",
            "stem": (r.get("stem_text") or "")[:160],
            "option_count": len(r.get("options") or []),
            # ★ 整题的小问数（2026-11-07）：训练页的徽章要显示「整题 · N 问」，
            #   否则这一行看起来就是「一道没有答案的分析题」—— 老师会去
            #   题干里找答案，而答案本来就长在每个小问上。
            "sub_count": len(r.get("sub_questions") or []),
            "line_range": [lo, hi] if lo is not None else None,
            "page": int(r.get("page") or (it.source_ref or {}).get("page") or 0),
            "warnings": list(r.get("warnings") or []),
            "verdict": (fb.action if fb else ""),
            "reason": (fb.reason if fb else ""),
            "reason_note": (fb.reason_note if fb else ""),
        })
    return out


def _range_of(seg: dict[str, Any]) -> tuple[int | None, int | None]:
    """题块的行区间。

    ★ 旧数据（2688 那批）`line_end == source_line`：切题时只记了起始行，
      结束行没填。这种情况**返回相同的两端**，让调用方知道
      「这不是完整区间」。`_iou` 会据此判定不可比（见下）。
    """
    lo = seg.get("source_line")
    hi = seg.get("line_end")
    if lo is None:
        return None, None
    try:
        lo = int(lo)
    except (TypeError, ValueError):
        return None, None
    try:
        hi = int(hi) if hi is not None else lo
    except (TypeError, ValueError):
        hi = lo
    return (lo, hi) if lo <= hi else (hi, lo)


def _baseline_of(item) -> dict[str, Any]:
    """一题的**导入时**切题结果（= 旧版产物，作为 `ai_output`）。

    ★★ G 组（2026-11-03）：优先读 `source_ref.seg_snapshot`。
      原来直接读 `raw_segment` —— 那是老师随后一直在改的东西。
      改完题干之后「系统当时切成了什么」拿不到了，训练页的 `before`
      就成了**改后**的文本，与老师给的 `after` 一比差异为空，
      「漏切 / 切碎了」永远 0 次：页面照常显示，训练毫无效果。

    ★ 存量批次没有快照 → **显式降级**并标 `snapshot=False`，
      由训练页显示「这条是老批次、原文已不可考」。
      不做「退回 raw_segment 凑一个」—— 那正是把污染后的数据当证据。
    """
    snap = (item.source_ref or {}).get("seg_snapshot")
    if isinstance(snap, dict) and snap:
        return {
            "seq": item.seq,
            "printed_seq": snap.get("printed_seq"),
            "qtype": str(snap.get("qtype") or ""),
            "source_line": snap.get("source_line"),
            "line_end": snap.get("line_end"),
            "kind": str(snap.get("kind") or "single"),
            "stem_text": str(snap.get("stem_text") or ""),
            "options": list(snap.get("options") or []),
            "figures": list(snap.get("figures") or []),
            "snapshot": True,
        }
    r = item.raw_segment or {}
    lo, hi = _range_of(r)
    return {
        "seq": item.seq,
        "printed_seq": r.get("printed_seq"),
        "qtype": r.get("qtype") or "",
        "source_line": lo,
        "line_end": hi,
        "kind": r.get("kind") or "single",
        # ★ 没有快照时这两个**故意留空**：拿当前文本冒充「切题原文」
        #   会让 diff 恒为空，训练数据全废且不报错。
        "stem_text": "",
        "options": [],
        "figures": [],
        "snapshot": False,
    }


def record_auto_figure_feedback(
    *,
    org_id: int,
    user,
    item,
    diff: list[dict[str, Any]],
    before: dict[str, Any],
    after: dict[str, Any],
    note: str = "",
) -> dict[str, Any]:
    """★ G 组：系统**自动**记一条「配图挂错了」的反馈。

    ★★ 为什么要有这条路（用户原话）：「切题训练不是不要了，而是要重做。
       能否在确认题目的过程中，系统记录教师对切题图片的改动，自动完训练？」

       `judge()`（训练页）要老师**专门**去训练页逐条判定，而老师的时间
       花在「把这一批录完」上 —— 于是训练页常年样本不足。老师在校对页
       改一次配图归属，这个动作本身就是一份 ground truth：
       系统给的是 `attach_point=A`，老师改成 `B`，等于标了一条
       「挂载点判错」的样本，而且**不额外占老师一秒钟**。

    ★ 记的是 `source=AUTO` + `review_state=""`（待复核）：
      自动记录的噪声不可避免（老师只是顺手调一下，不一定算判错），
      所以它**不直接进错误画像**，要老师在训练页复核（确认/否决）后才算。
      混进画像的表现是「画像说配图常挂错」，而其实大部分是合理调整。

    ★ 同一题**覆盖**上一条未复核的 AUTO 记录（与 `judge()` 同口径）：
      老师来回点几次挂载点会产生一堆噪声，而他要表达的是最后一次结果。
      ★ 只覆盖**未复核**的 —— 已复核（CONFIRMED/REJECTED）的是老师的结论，
      不许被后来的自动记录冲掉。
    """
    prev = (
        AIFeedback.objects.for_org(org_id)
        .filter(business_type=TRAIN_BUSINESS_TYPE, business_id=item.id,
                source=AIFeedbackSource.AUTO, review_state="")
        .order_by("-id").first()
    )
    fields = {
        "ai_output": before,
        "final_output": after,
        "diff": diff,
        "action": AIFeedbackAction.MODIFIED,
        "reason": FeedbackReason.FIGURE_ATTACH,
        "reason_note": str(note or "")[:200],
    }
    if prev is not None:
        for k, v in fields.items():
            setattr(prev, k, v)
        prev.save(update_fields=list(fields))
        return {"id": prev.id, "created": False}
    fb = AIFeedback.objects.create(
        org_id=org_id,
        ai_call_log=None,          # ★ 同 `judge()`：切题可能走纯规则通道
        task=AITask.OCR_QUESTION,
        business_type=TRAIN_BUSINESS_TYPE,
        business_id=item.id,
        source=AIFeedbackSource.AUTO,
        review_state="",           # ★ 待复核：复核后才进画像
        teacher_id=user.id,
        **fields,
    )
    return {"id": fb.id, "created": True}


def pending_review_count(org_id: int) -> int:
    """首页「切题训练 · N 条待复核」的 N（方案 A）。

    ★ 只数 **AUTO 且未复核**的：MANUAL 是老师在训练页自己判的，不需要复核；
      已复核的也不需要再出现。混着数会让这个数字只涨不落，
      老师点进去发现没有待办 —— 那正是「假入口」。
    """
    return AIFeedback.objects.for_org(org_id).filter(
        business_type=TRAIN_BUSINESS_TYPE,
        source=AIFeedbackSource.AUTO,
        review_state="",
    ).count()


def judge(*, batch, rows: list[dict], user) -> dict:
    """提交判定：逐题写 `AIFeedback`（同一题重复判定**覆盖**上一条）。

    `rows` 每项：`{item_id, verdict: "OK"|"FIX", reason?, note?,
                  line_range?: [lo,hi], qtype?}`

    ★★ 为什么覆盖而不是追加：
      训练页的进度是「已判定 12/30」，分子按**题**去重。
      追加写入会让同一题判两次后分子变 2，进度条超出分母，
      而命中率也会被重复样本拉偏 —— 全程不报错。

    ★ `verdict=FIX` 必须带 `reason`：没有原因就无法聚合画像，
      也就无法生成有针对性的草稿。这不是"建议填"，是硬拦。
    """
    from apps.ingest.models import IngestItem

    by_id = {int(it.id): it for it in
             IngestItem.objects.filter(batch=batch, id__in=[
                 int(r["item_id"]) for r in rows if r.get("item_id")])}
    written = 0
    skipped: list[dict] = []
    reason_counts: Counter[str] = Counter()

    with transaction.atomic():
        for row in rows:
            item = by_id.get(int(row.get("item_id") or 0))
            if item is None:
                # ★ 不静默跳过：跨批次的 item_id 会落到这里，
                #   不说出来的表现是「提交成功但进度没动」。
                skipped.append({"item_id": row.get("item_id"),
                                "why": "not_in_batch"})
                continue
            verdict = str(row.get("verdict") or "").upper()
            if verdict not in ("OK", "FIX"):
                skipped.append({"item_id": item.id, "why": "bad_verdict"})
                continue
            reason = str(row.get("reason") or "").upper() if verdict == "FIX" else ""
            if verdict == "FIX" and reason not in FeedbackReason.values:
                skipped.append({"item_id": item.id, "why": "reason_required"})
                continue
            note = str(row.get("note") or "").strip()[:200]
            if verdict == "FIX" and reason:
                reason_counts[reason] += 1

            final = _final_output(item, row, verdict)
            action = (AIFeedbackAction.ACCEPTED if verdict == "OK"
                      else AIFeedbackAction.MODIFIED)

            prev = (
                AIFeedback.objects.for_org(batch.org_id)
                .filter(business_type=TRAIN_BUSINESS_TYPE,
                        business_id=item.id, teacher_id=user.id)
                .order_by("-id").first()
            )
            if prev is None:
                AIFeedback.objects.create(
                    org_id=batch.org_id,
                    # ★ 一律为空：切题可能走纯规则（没有 AICallLog），
                    #   且 AICallLog 上没有批次维度，按时间窗去找就是猜。
                    ai_call_log=None,
                    task=AITask.OCR_QUESTION,
                    business_type=TRAIN_BUSINESS_TYPE,
                    business_id=item.id,
                    ai_output=_baseline_of(item),
                    final_output=final,
                    diff=_diff(_baseline_of(item), final),
                    action=action,
                    reason=reason,
                    reason_note=note,
                    teacher_id=user.id,
                )
            else:
                prev.action = action
                prev.reason = reason
                prev.reason_note = note
                prev.final_output = final
                prev.diff = _diff(prev.ai_output or _baseline_of(item), final)
                prev.save(update_fields=[
                    "action", "reason", "reason_note", "final_output", "diff"])
            written += 1

    return {
        "written": written,
        "skipped": skipped,
        "reason_counts": dict(reason_counts),
    }


def _final_output(item, row: dict, verdict: str) -> dict[str, Any]:
    """老师认可的结果。

    `OK` → 直接用基线（老师认了，切题结果就是最终结果）。
    `FIX` → 用老师给的区间/题型，没给的沿用基线（改一半也是改）。
    """
    base = _baseline_of(item)
    if verdict == "OK":
        return base
    rng = row.get("line_range")
    lo, hi = base.get("source_line"), base.get("line_end")
    if isinstance(rng, (list, tuple)) and len(rng) == 2:
        try:
            a, b = int(rng[0]), int(rng[1])
            lo, hi = (a, b) if a <= b else (b, a)
        except (TypeError, ValueError):
            # ★ 区间解析不出来就保留基线，并让 diff 体现「没变」——
            #   这比写一个 `[0,0]` 好：写 0 会被当成「整页一题」。
            pass
    return {
        **base,
        "source_line": lo,
        "line_end": hi,
        "qtype": str(row.get("qtype") or base.get("qtype") or ""),
        "source": "TRAIN",
    }


def _diff(before: dict, after: dict) -> list[dict]:
    """字段级差异（与 `AIFeedback.diff` 的 `[{path, from, to}]` 口径一致）。"""
    out: list[dict] = []
    for k in ("qtype", "source_line", "line_end", "printed_seq", "kind"):
        a, b = before.get(k), after.get(k)
        if a != b:
            out.append({"path": k, "from": a, "to": b})
    return out


# ══════════════════════════════════════════════════════════════
#  机构画像
# ══════════════════════════════════════════════════════════════


def profile(org_id: int) -> dict:
    """右侧画像：已判定 / 命中率 / Top 原因。"""
    from apps.ingest.models import IngestBatch, IngestItem

    batch_ids = list(
        IngestBatch.objects.for_org(org_id).filter(purpose="BANK")
        .values_list("id", flat=True)
    )
    item_ids = list(
        IngestItem.objects.for_org(org_id)
        .filter(batch_id__in=batch_ids).values_list("id", flat=True)
    )
    judged = _judged_map(org_id, item_ids)

    ok = sum(1 for fb in judged.values()
             if fb.action == AIFeedbackAction.ACCEPTED)
    fixes = [fb for fb in judged.values()
             if fb.action != AIFeedbackAction.ACCEPTED]
    counter = Counter(fb.reason for fb in fixes if fb.reason)
    labels = dict(FeedbackReason.choices)

    return {
        "item_total": len(item_ids),
        "judged": len(judged),
        "ok": ok,
        "fixed": len(fixes),
        "hit_rate": round(ok / len(judged), 4) if judged else None,
        "top_reasons": [
            {"reason": r, "label": str(labels.get(r, r)), "count": n}
            for r, n in counter.most_common(8)
        ],
        # ★ 两个门槛都返回：前端据此决定「生成草稿」按钮是否可点，
        #   并说明差多少。只返回布尔值会让老师不知道为什么点不动。
        "min_fixes_for_draft": MIN_FIXES_FOR_DRAFT,
        "can_generate": len(fixes) >= MIN_FIXES_FOR_DRAFT,
    }


# ══════════════════════════════════════════════════════════════
#  生成草稿
# ══════════════════════════════════════════════════════════════


def _active_template(org_id: int, key: str):
    """当前生效模板：机构优先，其次平台默认。**只读**。"""
    from apps.ai import prompts as prompt_center

    return prompt_center.load_template(key, org_id=org_id)


def _next_version(org_id: int, key: str, base_version: int) -> int:
    """新版本号 = 本机构该 key 下最大版本 + 1，且不低于 base+1。

    ★ 不能只写 `base_version + 1`：如果本机构已有 v5（DRAFT），
      再按平台默认 v1 算会得到 v2 → 撞 `uq_prompt_template` 唯一约束，
      抛的是数据库完整性错误，页面显示「生成失败」而原因不可读。
    """
    used = (
        AIPromptTemplate.objects.filter(org_id=org_id, key=key)
        .order_by("-version").values_list("version", flat=True).first()
    )
    return max(int(used or 0), int(base_version or 0)) + 1


def _fix_samples(org_id: int, limit: int = 60) -> list[AIFeedback]:
    """最近的修正样本（有原因的），按 id 倒序。

    ★★ G 组：只认两类：
      · `MANUAL` —— 老师在训练页判的；
      · `AUTO` + `review_state=CONFIRMED` —— 自动记录**经老师复核确认**的。

    ★ 未经复核的 AUTO **不进**：那里面必然有「老师只是顺手调一下」的
      噪声，让它直接进画像的表现是「配图挂错 30 次」，而其中 20 次
      其实是合理调整 —— 画像会据此写出错误的提示词，且全程不报错。
    """
    from django.db.models import Q

    return list(
        AIFeedback.objects.for_org(org_id)
        .filter(business_type=TRAIN_BUSINESS_TYPE)
        .filter(
            Q(source=AIFeedbackSource.MANUAL)
            | Q(source=AIFeedbackSource.AUTO, review_state=REVIEW_CONFIRMED)
        )
        .exclude(action=AIFeedbackAction.ACCEPTED)
        .exclude(reason="")
        .order_by("-id")[:limit]
    )


#: 自动记录的复核状态。★ 空串 = 待复核（进 `pending_review_count`）
REVIEW_CONFIRMED = "CONFIRMED"
REVIEW_REJECTED = "REJECTED"


def review_auto(
    *, org_id: int, feedback_ids: list[int], verdict: str, user=None,
) -> dict[str, Any]:
    """复核自动记录（G 组）：老师说「这确实算判错」或「这只是顺手调整」。

    ★ 只改 `review_state`，不删记录：删了就无法知道「这条已经看过」，
      下次还会出现在待复核里（数字只涨不落）。

    ★ `REJECTED` 的仍然留着，只是不进画像 —— 它反过来是一份
      「系统判对了、老师只是调整」的样本，将来可以用来校准自动记录的阈值。

    ★★ 不许跨机构改：`business_id` 来自本机构的反馈，
      但 `feedback_ids` 是前端传的，必须再过一遍 `for_org`。
    """
    verdict = str(verdict or "").upper()
    if verdict not in (REVIEW_CONFIRMED, REVIEW_REJECTED):
        return {"written": 0, "bad_verdict": True}
    ids = [int(i) for i in feedback_ids if str(i).isdigit()]
    qs = AIFeedback.objects.for_org(org_id).filter(
        pk__in=ids, business_type=TRAIN_BUSINESS_TYPE,
        source=AIFeedbackSource.AUTO)
    n = qs.update(review_state=verdict)
    return {
        "written": n,
        "verdict": verdict,
        "pending": pending_review_count(org_id),
    }


def pending_samples(org_id: int, limit: int = 20) -> list[dict[str, Any]]:
    """待复核的自动记录（训练页左栏用）。

    ★ 每条都带上「第几题 / 从哪挂到哪」，老师一眼能判 ——
      只给一个 feedback id 等于让他去翻卷子。
    """
    from apps.ingest.models import IngestItem

    rows = list(
        AIFeedback.objects.for_org(org_id)
        .filter(business_type=TRAIN_BUSINESS_TYPE,
                source=AIFeedbackSource.AUTO, review_state="")
        .order_by("-id")[:limit]
    )
    items = {it.id: it for it in
             IngestItem.objects.for_org(org_id).filter(
                 pk__in=[r.business_id for r in rows])}
    out: list[dict[str, Any]] = []
    for fb in rows:
        it = items.get(fb.business_id)
        before = fb.ai_output or {}
        after = fb.final_output or {}
        # ★ 撤销自动拆分这条**没有挂载点**（不是改挂载点，是否掉一次拆分）。
        #   直接取 `attach_point` 会得到两个空串，界面上显示成
        #   「（未挂）→（未挂）」—— 老师看不出这条在说什么，只能瞎点。
        #   这里给它一句人话，与改挂载点那种共享同一对字段。
        frm: object = before.get("attach_point")
        to: object = after.get("attach_point")
        if not frm and not to and before.get("auto_split"):
            n_blocks = before.get("blocks")
            frm = (f"已拆成 {n_blocks} 张" if n_blocks else "已自动拆分")
            to = "还原原图"
        out.append({
            "id": fb.id,
            "item_id": fb.business_id,
            "seq": getattr(it, "seq", None),
            "batch_id": getattr(it, "batch_id", None),
            "reason": fb.reason,
            "note": fb.reason_note,
            "from": frm,
            "to": to,
            "created_at": fb.created_at,
        })
    return out


def _line_texts(item) -> list[str]:
    """取题块对应行的原文（few_shot 的 input 侧）。

    ★ 从 `IngestPage.lines` 取，而不是从 `stem_text` 截一段：
      few_shot 要教模型「**行长什么样** → 该怎么切」，
      只给题干等于把答案也给了它。

    ★★ 结束行的三种来源，优先级从高到低：

      1. `line_end`（新数据有值）—— 用它。
      2. `line_end == source_line`（**旧数据的常态**：2688 全卷 51 题
         都是这样，切题时只记了起始行）—— 用「**下一题的起始行 - 1**」
         当边界。这不是猜：同一批次里下一题从哪一行开始是已知的，
         中间那些行就属于本题（选项、答案、解析都在这儿）。
      3. 没有下一题（最后一题）—— 取到本页末，仍受 `FEW_SHOT_LINES` 限制。

    ★ 不跨页：`IngestPage.lines` 是页内的，越页取会把下一页的行
      塞进这一题的示例里，而 few_shot 的长度上限本来就不许超过八行。

    ★ 拿不到就返回空列表，该样本从 few_shot 里剔除 —— 不做半截示例。
    """
    from apps.ingest.models import IngestItem, IngestPage

    r = item.raw_segment or {}
    lo, hi = _range_of(r)
    page_no = int(r.get("page") or (item.source_ref or {}).get("page") or 0)
    if lo is None or page_no <= 0:
        return []
    page = IngestPage.objects.filter(
        batch_id=item.batch_id, page_no=page_no).first()
    if page is None or not page.lines:
        return []
    # `IngestPage.lines` 是**页内**行表；`source_line` 是**全卷**行号，
    # 需要按前面各页行数偏移。这里用 page_no 之前的行数之和还原。
    offset = 0
    for p in IngestPage.objects.filter(
            batch_id=item.batch_id, page_no__lt=page_no).order_by("page_no"):
        offset += len(p.lines or [])
    start = lo - offset
    n_lines = len(page.lines)
    if start < 0 or start >= n_lines:
        return []

    end = hi - offset
    if end <= start:
        nxt = (
            IngestItem.objects.filter(batch_id=item.batch_id, seq__gt=item.seq)
            .order_by("seq").values_list("raw_segment", flat=True).first()
        )
        nxt_lo = (nxt or {}).get("source_line") if isinstance(nxt, dict) else None
        try:
            end = (int(nxt_lo) - offset - 1) if nxt_lo is not None else n_lines - 1
        except (TypeError, ValueError):
            end = n_lines - 1
        # 下一题可能在下一页（nxt_lo 大于本页末）→ 收到本页末
        end = min(end, n_lines - 1)
    end = min(end, n_lines - 1)
    if end < start:
        end = start

    rows = page.lines[start:min(end + 1, start + FEW_SHOT_LINES)]
    out: list[str] = []
    for row in rows:
        text = row.get("text") if isinstance(row, dict) else row
        if text:
            out.append(str(text))
    return out


def _desensitize(texts: list[str], org_id: int) -> list[str]:
    """脱敏（沿用 `apps.ai.masking` 的口径，不另写一套）。

    ★ 样本里可能出现学生姓名、班级、学校名。few_shot 会长期留在模板里
      被每一次调用读到，不脱敏等于把 PII 写进提示词库。

    ★★ `sanitize()` 返回的是 `SanitizedPayload`，**不是 dict**
      （见 `masking.__init__.sanitize` 的返回注解）。第一版写的是
      `isinstance(clean, dict)` 判真假 —— 恒为 False，于是每条样本都被
      「脱敏失败」剔掉，`generate_draft` 永远返回 `no_usable_example`，
      而日志里一句错都没有。取 `.data` 才是正文。
    """
    try:
        from apps.ai.masking import sanitize

        clean, _mapping, _names = sanitize(
            {"lines": texts}, org_id=org_id, persist_mapping=False)
        data = getattr(clean, "data", None)
        if not isinstance(data, dict):
            # ★ 大声报：这一条不报的话，症状只是"草稿老是生成不出来"，
            #   真因（脱敏层返回结构变了）根本反推不出来。
            logger.warning(
                "训练样本脱敏返回结构异常（期望 .data 为 dict，得到 %s）",
                type(clean).__name__)
            return []
        got = data.get("lines")
        if isinstance(got, list):
            return [str(x) for x in got]
        return []
    except Exception as exc:  # noqa: BLE001
        logger.warning("训练样本脱敏失败，本条不入 few_shot：%s", exc)
        return []


def _figure_few_shot(
    it, fb: AIFeedback, lines: list[str],
) -> dict[str, Any] | None:
    """`FIGURE_ATTACH` 的 few_shot 示例（G 组）。

    ★★ 输入必须是**快照里的**挂载点，不是当前的：
       `raw_segment.figures` 已经被老师改成正确答案了。拿它当 `input`
       等于把答案写进题目 —— 模型照抄即可，训练指标会一路飙红好看，
       但对真实卷面毫无作用（这是最难发现的一类假训练）。

    ★ 快照缺失（老批次）→ 返回 None，由调用方跳过这条：
      不做「退回当前值凑一条」，理由同上。
    """
    snap = (it.source_ref or {}).get("seg_snapshot")
    if not isinstance(snap, dict) or not snap:
        return None
    figs = list(snap.get("figures") or [])
    if not figs:
        return None
    before = fb.ai_output or {}
    after = fb.final_output or {}
    return {
        "reason": FeedbackReason.FIGURE_ATTACH,
        "input": {
            "lines": lines,
            "figures": [
                {"asset_id": f.get("asset_id"),
                 "attach_point": str(f.get("attach_point") or "")}
                for f in figs if isinstance(f, dict)
            ],
        },
        # ★ ground truth 就是挂载点：老师把这张图从 `from` 改到了 `to`
        "output": {
            "figures": [{
                "asset_id": after.get("asset_id") or before.get("asset_id"),
                "attach_point_from": str(before.get("attach_point") or ""),
                "attach_point_to": str(after.get("attach_point") or ""),
            }],
        },
        "support_item_ids": [int(fb.business_id)],
    }


def generate_draft(*, org_id: int, user, key: str | None = None) -> dict:
    """按本机构的修正样本生成一份 **DRAFT** 新版本模板。

    ★★ ACTIVE 一个字段都不改；平台默认（`org=None`）不碰。
      新行永远 `org_id = 本次触发的机构`、`status = DRAFT`。
    """
    from apps.ingest.ai_assist import SEGMENT_PROMPT_KEY, SEGMENT_SYSTEM

    key = key or SEGMENT_PROMPT_KEY
    fixes = _fix_samples(org_id)
    if len(fixes) < MIN_FIXES_FOR_DRAFT:
        return {
            "created": False,
            "why": "not_enough_fixes",
            "fixes": len(fixes),
            "need": MIN_FIXES_FOR_DRAFT,
        }

    base = _active_template(org_id, key)
    base_system = (base.system_prompt if base is not None else SEGMENT_SYSTEM)
    base_version = int(getattr(base, "version", 1) or 1)

    # ── 按原因分组，每类取最多 2 条做 few_shot ──
    grouped: dict[str, list[AIFeedback]] = {}
    for fb in fixes:
        grouped.setdefault(fb.reason, []).append(fb)

    from apps.ingest.models import IngestItem

    few_shot: list[dict] = []
    blocks: list[str] = []
    support_ids: list[int] = []
    reason_counts = {r: len(v) for r, v in grouped.items()}

    for reason, group in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
        guide = REASON_GUIDE.get(reason, "")
        if not guide:
            continue
        picked = group[:FEW_SHOT_PER_REASON]
        # ★★ 先挑示例，**再**写说明：说明里的支持样本 id 只能是真正进了
        #   few_shot 的那几条。反过来的话，取不到行文本的样本会被剔出
        #   few_shot，但说明里还写着「支持样本 #12」—— 那句话就无法复核，
        #   而「每条都要能指回样本」是这一块唯一的验收口径。
        used: list[int] = []
        for fb in picked:
            # ★ 必须带 org 过滤：`business_id` 来自反馈表，
            #   而反馈表已按本机构取过；这里再加一道是为了防止
            #   「反馈在 A 机构、题在 B 机构」这种历史脏数据把 B 校的
            #   卷面行带进 A 校的 few_shot（跨校污染，9.4 明令禁止）。
            it = IngestItem.objects.for_org(org_id).filter(
                pk=fb.business_id).first()
            if it is None:
                continue
            texts = _line_texts(it)
            if not texts:
                continue
            clean = _desensitize(texts, org_id)
            if not clean:
                continue
            final = fb.final_output or {}
            support_ids.append(int(fb.business_id))
            used.append(int(fb.business_id))
            # ★ G 组：`FIGURE_ATTACH` 的 ground truth 是**挂载点**，不是行区间。
            #   这一类要单独给结构 —— 混进「行文本 → 题块」的示例里，
            #   模型看到的是几行字配一个 `line_start/line_end`，
            #   学不到「这张图该挂哪个选项」，而示例还占着 FEW_SHOT_MAX 的名额。
            if reason == FeedbackReason.FIGURE_ATTACH:
                ex = _figure_few_shot(it, fb, clean)
                if ex is None:
                    # ★ 取不到快照里的图就不出示例（也不算支持样本）：
                    #   拿老师改过的当前 figures 当输入 = 把答案写进题目里。
                    support_ids.pop()
                    used.pop()
                    continue
                few_shot.append(ex)
            else:
                few_shot.append({
                    "reason": reason,
                    "input": {"lines": clean},
                    "output": {"questions": [{
                        "printed_seq": final.get("printed_seq"),
                        "type": final.get("qtype") or "",
                        "line_start": final.get("source_line"),
                        "line_end": final.get("line_end"),
                    }]},
                    # ★ 每条示例带支持样本，页面上能点回去看是哪一题。
                    "support_item_ids": [int(fb.business_id)],
                })
            if len(few_shot) >= FEW_SHOT_MAX:
                break
        if used:
            blocks.append(
                f"· {guide}\n"
                f"  （本机构因此被修正 {len(group)} 次，示例见 "
                f"{'、'.join('#%d' % i for i in used)}）"
            )
        if len(few_shot) >= FEW_SHOT_MAX:
            break

    if not few_shot:
        # ★ 一条可用示例都凑不出来时**不生成**：一份 only-说明、没有示例的
        #   「草稿」发出去等于让模型去猜，而页面会显示"已生成"。
        return {
            "created": False,
            "why": "no_usable_example",
            "fixes": len(fixes),
            "need": MIN_FIXES_FOR_DRAFT,
        }

    version = _next_version(org_id, key, base_version)
    system_prompt = (
        base_system.rstrip()
        + "\n\n【本机构卷面修正汇总（由训练页从已判定样本提炼）】\n"
        + "\n".join(blocks)
    )
    user_prompt = (
        "按下列行流切题。每行带 line_no（全卷行号）与 page。\n"
        "{{lines}}\n"
        "输出必须符合以下 JSON Schema：{{schema}}"
    )

    metrics = {
        "support_item_ids": sorted(set(support_ids)),
        "reason_counts": reason_counts,
        "fixes_total": len(fixes),
        "base_template_id": getattr(base, "id", None),
        "base_version": base_version,
        "generated_at": timezone.now().isoformat(),
        # ★ 回放必须先跑过才能发布；这里留空表示「尚未回放」，
        #   与「回放过了但没提升」是两种状态。
        "replay": None,
    }

    row = AIPromptTemplate.objects.create(
        org_id=org_id,
        key=key,
        subject=getattr(base, "subject", "") or "",
        grade_band=getattr(base, "grade_band", "") or "SECONDARY_VOCATIONAL",
        task=AITask.OCR_QUESTION,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        output_schema=getattr(base, "output_schema", None) or {},
        few_shot=few_shot,
        # ★ 术语表不继承：切题是结构任务，术语表会诱导模型改写题干用词
        #   （P1-1 校对那条「不挂术语表」的同一个理由）。
        glossary={},
        version=version,
        status=PromptTemplateStatus.DRAFT,
        metrics=metrics,
        created_by=user if getattr(user, "pk", None) else None,
    )
    return {
        "created": True,
        "id": row.id,
        "key": row.key,
        "version": row.version,
        "status": row.status,
        "few_shot": len(few_shot),
        "support_item_ids": metrics["support_item_ids"],
        "reason_counts": reason_counts,
        "base_version": base_version,
    }


# ══════════════════════════════════════════════════════════════
#  回放（三列指标）
# ══════════════════════════════════════════════════════════════


def _iou(a: tuple[int, int] | None, b: tuple[int, int] | None) -> float | None:
    """行区间 IoU。**不可比时返回 None**，不返回 0。

    ★ 为什么必须区分 None 与 0：
      旧数据 `line_end == source_line`（只记了起始行），与老师给的完整区间
      求交并比必然是 0.0x —— 把它算进均值，指标会显示"边界一塌糊涂"，
      而真相是**这段数据没有边界信息**。用 0 冒充「差」是造数。
    """
    if a is None or b is None:
        return None
    if a[0] == a[1] or b[0] == b[1]:
        # 单行区间来自「只记了起始行」的旧数据，不可比
        return None
    inter = max(0, min(a[1], b[1]) - max(a[0], b[0]) + 1)
    union = max(a[1], b[1]) - min(a[0], b[0]) + 1
    return (inter / union) if union > 0 else None


def _score(predicted: list[dict], golden: list[dict]) -> dict[str, Any]:
    """一批评分。`predicted` / `golden` 都是 `[{printed_seq, qtype, range}]`。

    三列：
      · 题数命中率 = min(切出, 应有) / max(切出, 应有)
      · 边界 IoU 均值（只对**双方都有完整区间**的题算，并报覆盖率）
      · 题型准确率（按 printed_seq 对齐，双方都有题型的才计入）
    """
    n_pred, n_gold = len(predicted), len(golden)
    if n_pred == 0 and n_gold == 0:
        return {"count_hit": None, "iou_mean": None, "type_acc": None,
                "n": 0, "iou_n": 0, "iou_coverage": None, "type_n": 0}
    count_hit = (min(n_pred, n_gold) / max(n_pred, n_gold)) if max(n_pred, n_gold) else None

    pred_by_seq = {p.get("printed_seq"): p for p in predicted
                   if p.get("printed_seq") is not None}
    gold_by_seq = {g.get("printed_seq"): g for g in golden
                   if g.get("printed_seq") is not None}

    ious: list[float] = []
    types_ok = types_n = 0
    for seq, g in gold_by_seq.items():
        p = pred_by_seq.get(seq)
        if p is None:
            continue
        v = _iou(p.get("range"), g.get("range"))
        if v is not None:
            ious.append(v)
        if p.get("qtype") and g.get("qtype"):
            types_n += 1
            if p["qtype"] == g["qtype"]:
                types_ok += 1

    comparable = sum(1 for g in golden if g.get("range") is not None)
    return {
        "count_hit": round(count_hit, 4) if count_hit is not None else None,
        "iou_mean": round(sum(ious) / len(ious), 4) if ious else None,
        "type_acc": round(types_ok / types_n, 4) if types_n else None,
        "n": n_gold,
        "iou_n": len(ious),
        "iou_coverage": (round(len(ious) / comparable, 4)
                         if comparable else None),
        "type_n": types_n,
    }


def _golden_batches(org_id: int) -> list[Any]:
    """golden set：本机构最近 N 个**已有判定**的批次。"""
    from apps.ingest.models import IngestBatch, IngestItem

    judged_items = list(
        AIFeedback.objects.for_org(org_id)
        .filter(business_type=TRAIN_BUSINESS_TYPE)
        .values_list("business_id", flat=True)
    )
    if not judged_items:
        return []
    batch_ids = list(
        IngestItem.objects.for_org(org_id)
        .filter(id__in=judged_items).values_list("batch_id", flat=True)
    )
    uniq: list[int] = []
    for b in batch_ids:
        if b not in uniq:
            uniq.append(b)
    return list(
        IngestBatch.objects.for_org(org_id)
        .filter(id__in=uniq).order_by("-id")[:GOLDEN_BATCHES]
    )


def _golden_of(batch) -> list[dict]:
    """golden：老师判定后的结果（`AIFeedback.final_output`）。

    ★ 只取**已判定**的题 —— 没判定的题没有 ground truth，
      把它的基线当答案等于拿旧版结果给旧版打分（必得满分）。
    """
    from apps.ingest.models import IngestItem

    items = {it.id: it for it in IngestItem.objects.filter(batch=batch)}
    judged = _judged_map(batch.org_id, list(items))
    out: list[dict] = []
    for item_id, fb in judged.items():
        it = items.get(item_id)
        if it is None:
            continue
        fin = fb.final_output or {}
        r = it.raw_segment or {}
        rng = None
        if fin.get("source_line") is not None and fin.get("line_end") is not None:
            try:
                rng = (int(fin["source_line"]), int(fin["line_end"]))
            except (TypeError, ValueError):
                rng = None
        if rng is None:
            rng = _range_of(r)
        out.append({
            "printed_seq": fin.get("printed_seq", r.get("printed_seq")),
            "qtype": fin.get("qtype") or r.get("qtype") or "",
            "range": rng,
        })
    return out


def _baseline_of_batch(batch) -> list[dict]:
    """baseline：**导入时**的切题结果（真实的旧版产物，不重跑）。"""
    from apps.ingest.models import IngestItem

    out: list[dict] = []
    for it in IngestItem.objects.filter(batch=batch).order_by("seq"):
        r = it.raw_segment or {}
        out.append({
            "printed_seq": r.get("printed_seq"),
            "qtype": r.get("qtype") or "",
            "range": _range_of(r),
        })
    return out


def _run_candidate(batch, draft) -> tuple[list[dict] | None, str]:
    """用**草稿模板**真跑一遍切题，得到「新版」输出。

    返回 `(predicted, why)`；`predicted is None` 表示跑不出来，`why` 说明原因。

    ★★ 为什么不「模拟」一个新版输出：
      草稿只改提示词，规则一行没动。规则能切对的样本，新版结果必然与基线
      相同；规则切错的样本，要改善**只能真让模型再切一次**。
      任何「假定修正已生效」的推算都会得出"必然提升"，
      那是自证，不是回放。
    """
    from apps.ingest.ai_assist import SEGMENT_SCHEMA, SEGMENT_SYSTEM, SEGMENT_PROMPT_KEY
    from apps.ingest.models import IngestPage

    pages = list(
        IngestPage.objects.filter(batch=batch).order_by("page_no"))
    if not pages:
        return None, "no_pages"
    lines: list[str] = []
    page_of: list[int] = []
    for p in pages:
        for row in (p.lines or []):
            text = row.get("text") if isinstance(row, dict) else row
            if not text:
                continue
            lines.append(str(text))
            page_of.append(int(p.page_no))
    if not lines:
        return None, "no_lines"

    try:
        from apps.ai.base import AIRequest
        from apps.ai.masking import sanitize
        from apps.ai.orchestrator import AIOrchestrator, CallContext

        payload = {
            "lines": [{"line_no": i + 1, "page": page_of[i], "text": t}
                      for i, t in enumerate(lines[:400])],
            "truncated": len(lines) > 400,
        }
        clean, mapping, names = sanitize(
            payload, org_id=batch.org_id, persist_mapping=False)
        req = AIRequest(
            task=AITask.OCR_QUESTION,
            prompt_template_key=draft.key,
            payload=clean,
            org_id=batch.org_id,
            output_schema=draft.output_schema or SEGMENT_SCHEMA,
            options={"temperature": 0.0},
        )
        ctx = CallContext(
            org_id=batch.org_id,
            teacher_id=None,
            business_type="ingest_training",
            business_id=draft.id,
            # ★ 空串 → 走模板中心；但模板中心按 (org, ACTIVE) 选，
            #   拿不到 DRAFT。所以这里显式给 system_prompt，
            #   而 user_prompt 由下面的 payload 直接带上（见 `_draft_messages`）。
            system_prompt=_draft_system(draft),
            mapping=mapping,
            field_names=names,
        )
        result = AIOrchestrator.invoke(req, ctx=ctx)
        if not result.ok:
            return None, f"ai_failed:{result.status}"
        if str(result.provider or "") == "echo":
            # ★ 回声桩会按 schema 的 required 填占位值 —— 拿它算出来的三列
            #   数字看起来像"真实回放"，其实全是 0。必须单独报。
            return None, "no_real_model"
        data = result.restored_data(mapping) or result.data or {}
        rows = data.get("questions") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return None, "bad_payload"
        out: list[dict] = []
        for q in rows:
            if not isinstance(q, dict):
                continue
            lo = q.get("line_start")
            hi = q.get("line_end", lo)
            rng = None
            try:
                if lo is not None:
                    rng = (int(lo), int(hi if hi is not None else lo))
            except (TypeError, ValueError):
                rng = None
            out.append({
                "printed_seq": q.get("seq"),
                "qtype": str(q.get("type") or ""),
                "range": rng,
            })
        return out, ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("训练回放调用失败 draft=%s：%s", draft.id, exc)
        return None, f"error:{type(exc).__name__}"


def _draft_system(draft) -> str:
    """草稿模板的 system prompt（含 few_shot 渲染）。"""
    parts = [draft.system_prompt or ""]
    shots = draft.few_shot or []
    if shots:
        parts.append("\n【示例】")
        for i, s in enumerate(shots, 1):
            parts.append(
                f"示例{i}（{s.get('reason', '')}）：\n"
                f"输入行：{json.dumps(s.get('input'), ensure_ascii=False)}\n"
                f"期望输出：{json.dumps(s.get('output'), ensure_ascii=False)}"
            )
    return "\n".join(p for p in parts if p).strip()


def _input_hash(batches: list[Any], draft) -> str:
    """回放输入指纹：同一批 golden + 同一份草稿 → 同一个 hash。

    ★ 用它实现「同输入同输出」：第一次回放的数字被固化进
      `metrics.replay`，之后相同 hash 直接复用，不再重跑模型
      （模型不是确定性的，重跑会让同一份草稿的指标每次都不一样，
      发布与否就成了抽签）。
    """
    payload = {
        "draft": [draft.id, draft.version, draft.system_prompt,
                  len(draft.few_shot or [])],
        "batches": [[b.id, (b.parse_log or {}).get("filename")] for b in batches],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def replay(draft, *, force: bool = False) -> dict:
    """回放：同一批 golden 上跑 旧（库里的基线）与 新（草稿模板）。

    ★ 结果写回 `draft.metrics["replay"]` 固化。
    ★ 无可比数据时返回 `status="unavailable"` 与原因，**并且不许发布**。
    """
    batches = _golden_batches(draft.org_id)
    if not batches:
        return {"status": "unavailable", "why": "no_golden_set"}

    h = _input_hash(batches, draft)
    saved = (draft.metrics or {}).get("replay") or {}
    if (not force and saved.get("input_hash") == h
            and saved.get("status") == "ok"):
        # ★ 固化复用：同一输入永远返回同一组数字。
        return saved

    per_batch: list[dict] = []
    base_acc: list[dict] = []
    cand_acc: list[dict] = []
    for b in batches:
        golden = _golden_of(b)
        if not golden:
            continue
        base = _baseline_of_batch(b)
        cand, why = _run_candidate(b, draft)
        if cand is None:
            return {
                "status": "unavailable",
                "why": why,
                "batch_id": b.id,
                "input_hash": h,
            }
        sb = _score(base, golden)
        sc = _score(cand, golden)
        base_acc.append(sb)
        cand_acc.append(sc)
        per_batch.append({
            "batch_id": b.id,
            "label": _batch_label(b),
            "baseline": sb,
            "candidate": sc,
        })

    if not per_batch:
        return {"status": "unavailable", "why": "no_judged_items"}

    def _avg(rows: list[dict], key: str) -> float | None:
        vals = [r[key] for r in rows if r.get(key) is not None]
        return round(sum(vals) / len(vals), 4) if vals else None

    result = {
        "status": "ok",
        "input_hash": h,
        "rendered_at": timezone.now().isoformat(),
        "batches": len(per_batch),
        # ★ 三列并排，基线 / 草稿 / 增量。前端只渲染这张表。
        "columns": [
            {
                "metric": "题数命中率",
                "baseline": _avg(base_acc, "count_hit"),
                "candidate": _avg(cand_acc, "count_hit"),
                "n": sum(r["n"] for r in cand_acc),
            },
            {
                "metric": "边界 IoU 均值",
                "baseline": _avg(base_acc, "iou_mean"),
                "candidate": _avg(cand_acc, "iou_mean"),
                "n": sum(r["iou_n"] for r in cand_acc),
                # ★ 覆盖率一起给出：IoU 只对双方都有完整区间的题算，
                #   覆盖率低时这个均值不可当结论。
                "coverage": _avg(cand_acc, "iou_coverage"),
            },
            {
                "metric": "题型准确率",
                "baseline": _avg(base_acc, "type_acc"),
                "candidate": _avg(cand_acc, "type_acc"),
                "n": sum(r["type_n"] for r in cand_acc),
            },
        ],
        "detail": per_batch,
    }
    metrics = dict(draft.metrics or {})
    metrics["replay"] = result
    draft.metrics = metrics
    draft.save(update_fields=["metrics", "updated_at"])
    return result


# ══════════════════════════════════════════════════════════════
#  发布
# ══════════════════════════════════════════════════════════════


def publish(*, draft, user) -> dict:
    """发布草稿：DRAFT → ACTIVE，旧 ACTIVE → ARCHIVED。

    ★★ 门槛（`--force` 也没有，这是硬拦）：
      1. 回放必须 `status="ok"`；
      2. 三列里**至少两列有值且严格提升**；
      3. 边界 IoU 若覆盖率 < 0.5，则该列不计入「提升」判定
         （分母太小时一个 0.02 的差别也能叫提升）。
      达不到就返回 `published=False` 与逐列对比，让页面把话说清楚。
    """
    rep = (draft.metrics or {}).get("replay") or {}
    if rep.get("status") != "ok":
        return {
            "published": False,
            "why": "replay_required",
            "replay_status": rep.get("status") or "missing",
            "replay_why": rep.get("why") or "",
        }

    improved = 0
    columns: list[dict] = []
    for col in rep.get("columns") or []:
        b, c = col.get("baseline"), col.get("candidate")
        usable = b is not None and c is not None
        if col.get("metric") == "边界 IoU 均值":
            cov = col.get("coverage")
            if cov is None or float(cov) < 0.5:
                # ★ 覆盖率不足 → 这一列不参与判定，但**仍然显示**，
                #   不能因为不参与就从表里删掉（那是在藏数据）。
                usable = False
        gain = (round(float(c) - float(b), 4) if usable else None)
        up = bool(usable and gain is not None and gain > 0)
        improved += 1 if up else 0
        columns.append({**col, "gain": gain, "improved": up, "usable": usable})

    if improved < 2:
        return {
            "published": False,
            "why": "no_improvement",
            "improved": improved,
            "need": 2,
            "columns": columns,
        }

    with transaction.atomic():
        # ★ 只归档**本机构**同 key 的 ACTIVE；平台默认（org 为空）不碰。
        AIPromptTemplate.objects.filter(
            org_id=draft.org_id, key=draft.key,
            status=PromptTemplateStatus.ACTIVE,
        ).exclude(pk=draft.pk).update(
            status=PromptTemplateStatus.ARCHIVED,
            updated_at=timezone.now(),
        )
        draft.status = PromptTemplateStatus.ACTIVE
        draft.metrics = {**(draft.metrics or {}), "published_at":
                         timezone.now().isoformat(),
                         "published_by": getattr(user, "id", None)}
        draft.save(update_fields=["status", "metrics", "updated_at"])

    from apps.ai import prompts as prompt_center

    prompt_center.invalidate(draft.key, org_id=draft.org_id)
    return {
        "published": True,
        "id": draft.id,
        "version": draft.version,
        "status": draft.status,
        "columns": columns,
    }


def drafts(org_id: int, *, key: str) -> dict:
    """草稿/生效模板列表（右侧第三块）。"""
    rows = (
        AIPromptTemplate.objects.filter(org_id=org_id, key=key)
        .order_by("-version")[:20]
    )
    base = _active_template(org_id, key)
    out: list[dict] = []
    for r in rows:
        rep = (r.metrics or {}).get("replay") or {}
        out.append({
            "id": r.id,
            "version": r.version,
            "status": r.status,
            "few_shot": len(r.few_shot or []),
            "support_item_ids": (r.metrics or {}).get("support_item_ids") or [],
            "reason_counts": (r.metrics or {}).get("reason_counts") or {},
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "replay": {
                "status": rep.get("status") or "missing",
                "why": rep.get("why") or "",
                "columns": rep.get("columns") or [],
            },
        })
    return {
        "items": out,
        # ★ 平台默认只有 key + 版本，**不含内容** —— 训练页不给它任何
        #   修改入口，连展示全文都没必要。
        "platform_default": ({
            "id": base.id, "version": base.version,
            "source": "org" if base.org_id else "platform",
        } if base is not None else None),
    }
