"""扫描/拍照填空题的 AI 自动批改（`scan_fill_blank`）。

═══════════════════════════════════════════════════════════════════
 为什么要有这个模块
═══════════════════════════════════════════════════════════════════

`GradingService.auto_grade_assignment()` 里，**扫描来源的填空题被整类跳过**
（`SCAN_AUTO_GRADABLE_TYPES` 只含选择/多选/判断），注释写的是「扫描卡只有
涂点，没有填空文字答案」。这句话对**答题卡涂点**成立，对**整页扫描 / 拍照**
不成立——手写填空的字就在纸上，只是没人去认。

于是一个班 45 人、每题填空题 45 份人工录分，全部压在老师身上。这就是
「填空的 AI 自动阅卷没有实现」的真身：不是判等算法没写（`judge.grade_blank`
六步、`ai.fill_blank_equiv` 语义判等都早就有了），而是**扫描这一条入口断了**。

本模块把断掉的那一段接上：

    精确题块切图 → 视觉转录（只读文本）→ 逐空判等 → 落分 / 转复核

═══════════════════════════════════════════════════════════════════
 三条口径（与主观题不同，因为填空有客观标答）
═══════════════════════════════════════════════════════════════════

 ① **判对直接落分、进统计**。填空的「对」是事实判断（等价于标答），
    不是教学决策；这类题在线上作答里本来就是全自动的，扫描没有理由更差。
 ② **判错也落分**，但 `method=AI_TRANSCRIBE` + 转录原文入库，
    教师一眼能看到「AI 看到的字」与「判分依据」，改分时不必猜。
 ③ ★★ **转录不可读 / 置信度低 / 空数对不上 → 一律 NEEDS_REVIEW，不猜。**
    这是最危险的一段：把 `0.5` 认成 `0.6` 会让一个满分学生变成 0 分，
    而且没人会去看。宁可多一份待复核，也不许静默判错。

═══════════════════════════════════════════════════════════════════
 三件本模块**故意不做**的事
═══════════════════════════════════════════════════════════════════

 ① **不覆盖教师的结论**：`TEACHER_CONFIRMED` / `TEACHER_MODIFIED` /
    `MANUAL_ENTERED` 一律跳过（`SKIPPED_LOCKED`）。
 ② **不改学生作答原文**：转录文本只进 `score_points`，`response` 一个字不动
    —— 它是证据，改了就没法追。
 ③ **不批量塞进 atomic 事务**：一次视觉调用 5–15 秒，45 份挤在一个事务里
    会把连接池耗死。批量入口由调用方逐条调 `grade_one()`，每条自己开事务。
"""
from __future__ import annotations

import logging
import re
from typing import Any

from apps.common.constants import GradingMethod, ScoreState
from apps.grading.judge import GradingOutcome, grade_objective, normalize_text, similarity

logger = logging.getLogger(__name__)

#: 一次批量最多处理多少份（每份一次视觉调用，按 10s 算 60 份 ≈ 10 分钟）。
MAX_STUDENTS = 60

#: 单份成本上限（元）。转录 + 可能的语义判等两次调用。
MAX_COST_YUAN = 0.05

#: 转录置信度低于此值不进统计：认不清就不判。
MIN_LEGIBLE_CONFIDENCE = 0.45

#: 空数对不上、转录不可读等「不猜」场景的统一状态码。
STATUS_OK = "OK"
STATUS_NEEDS_REVIEW = "NEEDS_REVIEW"
STATUS_SKIPPED_LOCKED = "SKIPPED_LOCKED"
STATUS_SKIPPED_NOT_FILL_BLANK = "SKIPPED_NOT_FILL_BLANK"
STATUS_NO_CROP = "NO_CROP"
STATUS_FAILED = "FAILED"

#: 判定来源留痕：写进 `score_points["source"]`。
SOURCE_AI_TRANSCRIBE = "AI_TRANSCRIBE"

#: 这些状态是「人已经定过」的，AI 不得覆盖。
_LOCKED_STATES = frozenset({
    ScoreState.TEACHER_CONFIRMED,
    ScoreState.TEACHER_MODIFIED,
    ScoreState.MANUAL_ENTERED,
})

def split_transcription(text: str, blank_count: int) -> list[str] | None:
    """把一段转录文本切成 N 个空。

    ★ 返回 `None` = **切不出来**，调用方必须转人工，不许猜。
      猜错的后果是「第 2 空拿到第 1 空的文本」，判分看起来正常、分数全错。

    优先级：
      1. 单空（`blank_count <= 1`）→ 整段就是要的
      2. 分隔符切分（`；` `|` `\\t` 两个以上空格）
      3. 再放宽到逗号/顿号/单空格
      4. 都不成 → `None`
    """
    s = str(text or "").strip()
    if blank_count <= 1:
        return [s] if s else [""]
    if not s:
        return None
    for pattern in (r"[；;|｜\t]+|\s{2,}", r"[，,、\s]+"):
        parts = [p.strip() for p in re.split(pattern, s) if p.strip()]
        if len(parts) == blank_count:
            return parts
    return None


def looks_like_partial(parts: list[str], stds: list[str]) -> str:
    """转录结果是不是「标答的一部分」——即**漏读了**而不是答错了。

    返回命中的标答（空串表示不怀疑）。

    ★★ 为什么必须有这一条：实测作业 3277 第 4504 题（标答 `70—80`），
      学生 605 的切图里只框到 `80`，模型如实转录 `80`，规则判「不匹配」
      → **0 分直接进统计**。一个写对了范围的学生凭空丢分，而且没有任何
      人会发现——它看起来就是一份正常判完的卷子。

      判错时只要转录是标答的子串（或字面高度相似），一律当作**漏读**
      转人工，不许落 0 分。代价是多一份待复核，收益是不冤枉人。
    """
    for p in parts:
        raw = str(p or "").strip()
        if not raw:
            continue
        pn = normalize_text(raw)
        if not pn:
            continue
        for std in stds:
            sn = normalize_text(std)
            if not sn:
                continue
            if pn in sn or sn in pn:
                return std
            # ★★ 短答案**不做字面模糊**：`0.6` 与 `0.5` 归一化后只差一个
            #   字符，相似度 0.67 ≥ 0.6，会把「学生真写错了」误判成「AI 漏读」。
            #   三个字符的答案没有「部分相似」这回事——要么是子串（漏读），
            #   要么就是另一个答案（写错）。长答案才用模糊兜「多认了标点」。
            if min(len(pn), len(sn)) <= 3:
                continue
            if similarity(pn, sn) >= 0.6:
                return std
    return ""


class ScanFillBlankService:
    """扫描填空「转录 → 判等 → 落分」的编排层。"""

    # ══════════════════════════════════════════════════════════
    #  单条
    # ══════════════════════════════════════════════════════════
    @classmethod
    def grade_one(
        cls,
        *,
        org_id: int,
        assignment_id: int,
        student_id: int,
        paper_item_id: int,
        operator_id: int | None = None,
        max_cost_yuan: float | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """把一个学生的一道填空题判完。

        `force=True` 允许对 `NEEDS_REVIEW` 重跑（教师主动点第二次）。
        已定稿的记录无论 `force` 都不覆盖——那是人的结论。
        """
        from apps.grading.models import ScoreResult
        from apps.grading.services import GradingService

        item = cls._item(org_id, paper_item_id)
        qtype = str(getattr(item.question, "type", "") or "")
        if qtype != "FILL_BLANK":
            return cls._res(STATUS_SKIPPED_NOT_FILL_BLANK,
                            error=f"题型是 {qtype}，本入口只处理填空题")

        existing = (
            ScoreResult.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, student_id=student_id,
                    paper_item_id=paper_item_id)
            .first()
        )
        if existing is not None and str(existing.state) in _LOCKED_STATES:
            return cls._res(STATUS_SKIPPED_LOCKED,
                            error="这一份已由教师定稿，AI 不覆盖",
                            score=str(existing.score),
                            state=str(existing.state))
        if (existing is not None
                and str(existing.state) == ScoreState.NEEDS_REVIEW
                and not force):
            # 已经判过一次且结论是「拿不准」。重跑要人明确要求，否则
            # 每点一次批量就把同一份重判一遍，钱花了结论没变。
            return cls._res(STATUS_NEEDS_REVIEW,
                            error="上次判定为存疑；如需重判请勾选强制重跑",
                            state=str(existing.state))

        # ★ 必须有评分行才能挂转录与判据：扫描填空按设计不建行，
        #   所以先补一条 PENDING 空行（只建行不给分）。
        #   ★★ `ensure_score_row` 挂在 `SubjectiveScoreService` 上（P1 为
        #     主观题加建议时写的），不是 `GradingService`——按类名想当然
        #     调用会直接 AttributeError。
        from apps.grading.services import SubjectiveScoreService

        sr = existing or SubjectiveScoreService.ensure_score_row(
            org_id=org_id, assignment_id=assignment_id,
            paper_item_id=paper_item_id, student_id=student_id,
        )

        # ★★ 按份补切图（2026-11-21）：列表与取图都不再现生成切图
        #   （见 `ReviewStudentsQuerySerializer.ensure_crops` 默认值），
        #   但模型必须吃「精确题块」。所以补在这里 —— 只补当前这一份，
        #   有切图时函数内部直接返回，零额外开销。
        #   ★ 历史卡第一次批会慢一点（一次整页图解码 + 裁剪），
        #     这是「按需」的代价，比打开题目时给 200 人全补划算得多。
        try:
            from apps.omr.crops import ensure_crops_for_student_item

            ensure_crops_for_student_item(
                org_id, assignment_id, student_id, paper_item_id)
        except Exception as exc:            # noqa: BLE001 —— 补不到就按无图走
            import logging
            logging.getLogger(__name__).warning(
                "批改前补切图失败 student=%s item=%s: %s",
                student_id, paper_item_id, exc)

        return cls._grade_into(
            org_id=org_id, item=item, sr=sr,
            operator_id=operator_id,
            max_cost_yuan=(MAX_COST_YUAN if max_cost_yuan is None
                           else max_cost_yuan),
        )

    # ══════════════════════════════════════════════════════════
    #  整题批量
    # ══════════════════════════════════════════════════════════
    @classmethod
    def grade_item(
        cls,
        *,
        org_id: int,
        assignment_id: int,
        paper_item_id: int,
        student_ids: list[int] | None = None,
        operator_id: int | None = None,
        max_students: int | None = None,
        max_cost_yuan: float | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """把一个班这道填空题批量判完，逐条独立（一条失败不影响其余）。"""
        from apps.assignment.models import AssignmentStudent

        item = cls._item(org_id, paper_item_id)
        qtype = str(getattr(item.question, "type", "") or "")
        if qtype != "FILL_BLANK":
            return {
                "status": STATUS_SKIPPED_NOT_FILL_BLANK,
                "error": f"题型是 {qtype}，本入口只处理填空题",
                "total": 0, "graded": 0, "needs_review": 0,
                "skipped": 0, "failed": 0, "items": [],
            }

        qs = AssignmentStudent.objects.for_org(org_id).filter(
            assignment_id=assignment_id)
        if student_ids:
            qs = qs.filter(student_id__in=student_ids)
        limit = max(1, min(int(max_students or MAX_STUDENTS), MAX_STUDENTS))
        students = list(qs.values_list("student_id", flat=True)[:limit])

        rows: list[dict[str, Any]] = []
        graded = needs_review = skipped = failed = 0
        for sid in students:
            try:
                r = cls.grade_one(
                    org_id=org_id, assignment_id=assignment_id,
                    student_id=sid, paper_item_id=paper_item_id,
                    operator_id=operator_id,
                    max_cost_yuan=max_cost_yuan, force=force,
                )
            except Exception as exc:                    # noqa: BLE001
                # ★ 逐条兜底：一份读图失败不该让整班停在半路。
                failed += 1
                rows.append({"student_id": sid, "status": STATUS_FAILED,
                             "error": str(exc)[:200]})
                continue
            rows.append({"student_id": sid, **r})
            st = r["status"]
            if st == STATUS_OK:
                graded += 1
                if r.get("state") == str(ScoreState.NEEDS_REVIEW):
                    needs_review += 1
            elif st == STATUS_NEEDS_REVIEW:
                needs_review += 1
            else:
                skipped += 1

        return {
            "status": STATUS_OK if not failed else "PARTIAL",
            "total": len(students),
            "graded": graded,
            "needs_review": needs_review,
            "skipped": skipped,
            "failed": failed,
            "items": rows,
        }

    # ══════════════════════════════════════════════════════════
    #  内部
    # ══════════════════════════════════════════════════════════
    @staticmethod
    def _item(org_id: int, paper_item_id: int):
        from apps.common.exceptions import ErrorCode, ZfError
        from apps.paper.models import PaperItem

        item = (
            PaperItem.objects.for_org(org_id)
            .filter(pk=paper_item_id)
            .select_related("question")
            .first()
        )
        if item is None:
            raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="卷面题不存在")
        return item

    @staticmethod
    def _res(status: str, **kw: Any) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": status,
            "transcription": None,
            "transcription_confidence": None,
            "score": None,
            "max_score": None,
            "method": None,
            "state": None,
            "equivalent": None,
            "confidence": None,
            "note": "",
            "error": "",
            "cost_yuan": 0.0,
        }
        out.update(kw)
        return out

    @classmethod
    def _grade_into(
        cls, *, org_id: int, item, sr, operator_id: int | None,
        max_cost_yuan: float,
    ) -> dict[str, Any]:
        """转录 + 判等 + 落分。`sr` 一定已存在（可能是刚补的空行）。"""
        from apps.grading.crop_vision import CropVisionService
        from apps.grading.services import GradingService

        tr = CropVisionService.transcribe_score(
            org_id=org_id, score_result_id=sr.id,
            operator_id=operator_id, max_cost_yuan=max_cost_yuan,
        )
        text = str(tr.get("transcription") or "").strip()
        t_conf = tr.get("confidence")
        note = str(tr.get("note") or "")
        cost = float(tr.get("cost_yuan") or 0.0)

        # ── 闸门一：连图都没有 ──
        if tr.get("status") == "FAILED" and not text:
            return cls._res(
                STATUS_NO_CROP,
                error=str(tr.get("error") or "没有可用的题块切图"),
                note=note,
            )
        # ── 闸门二：认不清 ──
        # ★★ 2026-11-22 试过并**放弃**的一条改动（实测数据否掉了它）：
        #   原打算「转录为空时再看一眼作答区有没有笔迹，没笔迹就直接判 0 分」，
        #   省掉这一桶复核（占待复核的 49%）。按 43 条真实记录量了「墨迹
        #   外接框高 / 切图高」：空转录的 15 条里只有 4 条 ≈0.01（真空白），
        #   另 11 条在 0.28–1.00（**学生写了，是模型读不出来**），
        #   与「有转录」的 209 条（中位 0.89）几乎重叠 —— 没有可分界。
        #   按它判 0 会把「写了但写得潦草」判成「没写」，正好是自动判分
        #   最危险的方向。因此这一桶**保持转人工**。
        #   ★ 另一条实测结论：印刷下划线是虚线，宽度不足检测核（框宽/3）
        #     的分段会漏过「剔除长横线」这一步 ⇒ `detect_ink_bbox` 在**空白**
        #     切图上也会返回有墨。任何基于它的「判空」都不可信。
        if not text or tr.get("legible") is False or (
            isinstance(t_conf, (int, float)) and t_conf < MIN_LEGIBLE_CONFIDENCE
        ):
            cls._write_review(
                org_id=org_id, item=item, sr=sr, transcription=text,
                t_conf=t_conf, note=note or "转录不可读或置信度过低",
                reason="AI 看不清这份手写填空，转人工",
            )
            return cls._res(
                STATUS_NEEDS_REVIEW, transcription=text or None,
                transcription_confidence=t_conf,
                score="0", max_score=str(item.score),
                method=str(GradingMethod.AI_TRANSCRIBE),
                state=str(ScoreState.NEEDS_REVIEW),
                note=note, error="转录不可读，已转人工复核", cost_yuan=cost,
            )

        answer = GradingService._std_answer(item) or {}
        blanks = [b for b in (answer.get("blanks") or []) if isinstance(b, dict)]
        stds: list[str] = []
        for b in blanks:
            stds.extend(str(a).strip() for a in (b.get("accepted") or [])
                        if str(a or "").strip())

        parts = split_transcription(text, max(1, len(blanks)))
        if parts is None:
            cls._write_review(
                org_id=org_id, item=item, sr=sr, transcription=text,
                t_conf=t_conf, note=note,
                reason=(f"这道题有 {len(blanks)} 个空，但转录结果是"
                        f"「{text[:40]}」，切不出对应的空数"),
            )
            return cls._res(
                STATUS_NEEDS_REVIEW, transcription=text,
                transcription_confidence=t_conf,
                score="0", max_score=str(item.score),
                method=str(GradingMethod.AI_TRANSCRIBE),
                state=str(ScoreState.NEEDS_REVIEW), note=note,
                error="空的个数对不上，已转人工复核", cost_yuan=cost,
            )

        outcome = grade_objective(
            question_type="FILL_BLANK",
            student_raw=parts,
            answer=answer,
            subject=getattr(item.question, "subject", None) or None,
        )
        if outcome is None:
            return cls._res(STATUS_FAILED, error="填空题判分返回空结果")

        # ── 闸门三：规则拿不准 → 让 AI 判一次语义等价 ──
        equivalent: bool | None = None
        ai_conf: float | None = None
        if outcome.needs_review and stds:
            equivalent, ai_conf, ai_note = cls._ai_equiv(
                org_id=org_id, sr=sr, item=item,
                stds=stds, student_text=" ".join(parts),
                operator_id=operator_id, max_cost_yuan=max_cost_yuan,
            )
            note = (note + " " + ai_note).strip() if ai_note else note
            if equivalent is not None:
                outcome = GradingOutcome(
                    ratio=outcome.ratio if not equivalent else 1,
                    method=str(GradingMethod.AI_EQUIV),
                    confidence=float(ai_conf or 0.8),
                    needs_review=False if equivalent else outcome.needs_review,
                    matched=outcome.matched,
                    detail=(("AI 判等价：" if equivalent else "AI 判不等价：")
                            + (ai_note or "")),
                    result_code="AI_EQUIV",
                )

        # ── 闸门四：判错、但转录只是标答的一部分 → 大概率漏读，不许落 0 ──
        #   ★ 这条闸门必须在「判错」路径上，判对不受影响：
        #     判对说明转录足够完整，没有漏读的必要条件。
        if outcome.ratio == 0 and not outcome.needs_review:
            partial_of = looks_like_partial(parts, stds)
            if partial_of:
                outcome = GradingOutcome(
                    ratio=0,
                    method=outcome.method,
                    confidence=0.0,
                    needs_review=True,
                    matched=None,
                    # ★ 文案要写清「两种可能」，别只写「疑似漏读」（2026-11-22）：
                    #   实测这一类里多数是**学生真只写了一半**（如标答 `70~80`
                    #   只写 `70`），少数才是切图漏字。只写「疑似漏读」会让
                    #   老师以为是系统故障，去查切图；写清两种可能，他看原图
                    #   一眼就能定，复核成本从「排查」降到「看一眼」。
                    detail=(f"转录是「{' '.join(parts)}」，而标答是「{partial_of}」——"
                            "要么学生只写了一半，要么切图漏了字；"
                            "看一眼原图即可定，未给 0 分"),
                    result_code="AI_PARTIAL_READ",
                )
                note = (note + " 转录疑似不完整").strip()

        # ── 复合置信度：转录与判等**取小**，任一环节没底就不进统计 ──
        conf = float(outcome.confidence or 0.0)
        if isinstance(t_conf, (int, float)):
            conf = min(conf, float(t_conf))
        if outcome.needs_review:
            conf = min(conf, 0.2)      # 强制落 NEEDS_REVIEW（阈值 0.30）

        final = GradingOutcome(
            ratio=outcome.ratio,
            method=str(GradingMethod.AI_TRANSCRIBE),
            confidence=conf,
            needs_review=outcome.needs_review,
            matched=outcome.matched,
            detail=outcome.detail,
            result_code=outcome.result_code,
        )
        written = GradingService._write_score(
            org_id=org_id,
            assignment_id=sr.assignment_id,
            student_id=sr.student_id,
            paper_item_id=sr.paper_item_id,
            response_id=sr.response_id,
            outcome=final,
            max_score=item.score,
            extra_points={
                # ★ 教师判分时要看的三件事：AI 看到的字、它有多确定、
                #   规则原本怎么判的（AI 只是兜底，不是全部）。
                "source": SOURCE_AI_TRANSCRIBE,
                "transcription": text,
                "transcription_confidence": t_conf,
                "rule_method": str(outcome.method),
                "rule_detail": outcome.detail,
                "note": note,
            },
        )
        try:
            GradingService.after_score_change(
                org_id=org_id, student_id=sr.student_id,
                assignment_id=sr.assignment_id,
                paper_item_ids=[sr.paper_item_id],
                trigger="AI_SCAN_FILL_BLANK",
            )
        except Exception as exc:                        # noqa: BLE001
            # ★ 学情重算是附属动作，失败不该让「已判好的分」回滚。
            logger.warning("扫描填空判分后重算失败 sr=%s: %s", sr.id, exc)

        return cls._res(
            STATUS_OK,
            transcription=text,
            transcription_confidence=t_conf,
            score=str(written.score),
            max_score=str(item.score),
            method=str(written.method),
            state=str(written.state),
            equivalent=equivalent,
            confidence=written.confidence,
            note=note,
            cost_yuan=cost,
        )

    @staticmethod
    def _ai_equiv(
        *, org_id: int, sr, item, stds: list[str], student_text: str,
        operator_id: int | None, max_cost_yuan: float,
    ) -> tuple[bool | None, float | None, str]:
        """存疑区间补一次语义等价判定。失败不抛，返回 `(None, None, 说明)`。"""
        from apps.ai import fill_blank_equiv as ai_equiv

        snap = item.snapshot_json or {}
        try:
            out = ai_equiv.judge(
                org_id=org_id,
                question_type="FILL_BLANK",
                stem=str(snap.get("stem_text")
                         or getattr(item.question, "stem_text", "") or ""),
                standard_answers=stds,
                student_answer=student_text,
                course_code=str(getattr(
                    getattr(item.question, "course", None), "code", "") or ""),
                score_result_id=sr.id,
                operator_id=operator_id,
                max_cost_yuan=max_cost_yuan,
            )
        except Exception as exc:                        # noqa: BLE001
            logger.warning("填空语义判等失败 sr=%s: %s", sr.id, exc)
            return None, None, ""

        if out.get("status") != ai_equiv.STATUS_OK:
            return None, None, ""
        return bool(out.get("equivalent")), out.get("confidence"), str(
            out.get("reason") or "")

    @staticmethod
    def _write_review(
        *, org_id: int, item, sr, transcription: str,
        t_conf: float | None, note: str, reason: str,
    ) -> None:
        """把「不敢下结论」写成一条 NEEDS_REVIEW 记录（0 分 + 原因）。

        ★ 必须落一条记录而不是什么都不做：什么都不做的话，阅卷页
          与「还没跑过 AI」看起来一模一样，老师永远不知道该去复核它。
        """
        from apps.grading.judge import GradingOutcome
        from apps.grading.services import GradingService

        GradingService._write_score(
            org_id=org_id,
            assignment_id=sr.assignment_id,
            student_id=sr.student_id,
            paper_item_id=sr.paper_item_id,
            response_id=sr.response_id,
            outcome=GradingOutcome(
                ratio=0,
                method=str(GradingMethod.AI_TRANSCRIBE),
                confidence=0.0,
                needs_review=True,
                detail=reason,
                result_code="AI_UNREADABLE",
            ),
            max_score=item.score,
            extra_points={
                "source": SOURCE_AI_TRANSCRIBE,
                "transcription": transcription,
                "transcription_confidence": t_conf,
                "note": note,
                "ai_review_reason": reason,
            },
        )
