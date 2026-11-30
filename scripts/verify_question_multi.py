"""第十轮第 6 项 · 整题化（`Question.sub_questions`）验收。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 ZF_CACHE=locmem \
      <python> scripts/verify_question_multi.py

分组：
  M  schema + 回退闸门（`scripts/rollback_multi_to_groups.py`）

★ 全部在**必定回滚的事务**里自建数据（设计 §7 的硬要求）：活库里的题目
  随时可能被老师改，拿它当断言对象等于让判据随人漂。
★ 唯一读活库的地方是「取一个 org / course / bank / 配图」当外键，只读不写。
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from django.db import connection, transaction  # noqa: E402

from apps.common.exceptions import ValidationFailed, ZfError  # noqa: E402

from apps.knowledge.models import Course  # noqa: E402
from apps.media.models import Asset  # noqa: E402
from apps.accounts.models import User  # noqa: E402
from apps.org.models import Org  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    FigureAttachPoint,
    Question,
    QuestionGroup,
    QuestionImage,
)
from apps.questionbank.services import QuestionService  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"OK   {name}" + (f"  → {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"FAIL {name}" + (f"  → {detail}" if detail else ""))


def _load_rollback():
    """按文件路径装载回退脚本（它不在包内，不能 `import scripts.xxx`）。"""
    path = ROOT / "scripts" / "rollback_multi_to_groups.py"
    spec = importlib.util.spec_from_file_location("_rollback_multi", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    rb = _load_rollback()

    # ── 只读：取外键素材 ──
    org = Org.objects.first()
    course = Course.objects.filter(org_id=org.pk).first() if org else None
    asset = Asset.objects.filter(kind="QUESTION_FIGURE").order_by("-pk").first()
    author = User.objects.filter(org_id=org.pk).order_by("pk").first() if org else None
    if not (org and course and asset and author):
        check("M00 活库里能找到 org / course / 配图资源", False,
              "缺基础数据（org / course / 配图 / 用户），M 组无法自建")
        print(f"PASS {PASS} / FAIL {FAIL}")
        return 1
    check("M00 活库里能找到 org / course / 配图资源",
          True, f"org={org.pk} course={course.pk} asset={asset.pk} user={author.pk}")

    # ── M1 · 挂载点枚举 ──
    check("M01 `SUB_n` 挂载点已进枚举（小问图不落裸 asset 列表）",
          FigureAttachPoint.SUB_1 == "SUB_1"
          and FigureAttachPoint.SUB_9 == "SUB_9"
          and FigureAttachPoint.SUB_12 == "SUB_12", "")

    groups_before = QuestionGroup.objects.count()

    with transaction.atomic():
        # 自建一道「两小问」的分析题（第 1 问分析、第 2 问计算）
        q = QuestionService.create_question(
            org_id=org.pk, course_id=course.pk,
            question_type="ANALYSIS",
            stem_text="如图 6-2-10 所示为某螺旋压力机机构，请回答下列问题。",
            answer={},
            source_type="TEACHER_INPUT",
            created_by_id=author.pk,
            check_duplicate=False,
        )
        q.sub_questions = [
            {"no": 1, "stem_text": "指出该机构的组成。", "qtype": "ANALYSIS",
             "answer": {"text": "由带传动、齿轮传动、曲柄滑块机构组成"},
             "answer_text": "由带传动、齿轮传动、曲柄滑块机构组成", "score": 3},
            {"no": 2, "stem_text": "计算该机构的自由度。", "qtype": "CALCULATION",
             "answer": {"text": "F=1"}, "answer_text": "F=1", "score": 5},
        ]
        q.sub_count = len(q.sub_questions)
        q.save(update_fields=["sub_questions", "sub_count", "updated_at"])

        check("M02 小问数与小问列表一致", q.sub_count == len(q.sub_questions) == 2,
              f"sub_count={q.sub_count} len={len(q.sub_questions)}")

        # M03 反证：不是整题的题，`sub_count` 必须是 0（不许 `or 1` 兜底）
        plain = QuestionService.create_question(
            org_id=org.pk, course_id=course.pk, question_type="SINGLE_CHOICE",
            stem_text="普通单选题：下列哪一项是正确的？", answer={"value": "A"},
            options=[{"label": "A", "content_text": "对"},
                     {"label": "B", "content_text": "错"},
                     {"label": "C", "content_text": "错"},
                     {"label": "D", "content_text": "错"}],
            created_by_id=author.pk,
            check_duplicate=False,
        )
        plain.refresh_from_db()
        check("M03 非整题的 `sub_count` 是 0（不用 `or 1` 假装）",
              plain.sub_count == 0 and plain.sub_questions == [],
              f"sub_count={plain.sub_count}")

        # 小问图 + 材料图各挂一张
        QuestionImage.objects.create(
            org_id=org.pk, question=q, asset=asset,
            attach_point=FigureAttachPoint.MATERIAL, review_status="CONFIRMED")
        QuestionImage.objects.create(
            org_id=org.pk, question=q, asset=asset,
            attach_point="SUB_2", review_status="CONFIRMED")

        # ── M04 · 回退闸门：整题 → 题组 + 小题 ──
        plan = rb._plan(q)
        check("M04 回退计划认得 2 个小问、1 张材料图、1 张小问图",
              len(plan["subs"]) == 2 and len(plan["material_ids"]) == 1
              and sum(len(v) for v in plan["sub_images"].values()) == 1,
              f"subs={len(plan['subs'])} material={plan['material_ids']} "
              f"sub_img={ {k: len(v) for k, v in plan['sub_images'].items()} }")

        res = rb._execute(plan)
        group = QuestionGroup.objects.get(pk=res["group_id"])
        children = list(Question.objects.filter(pk__in=res["children"])
                        .order_by("group_seq"))
        check("M05 拆出题组与 2 道小题",
              len(children) == 2 and all(c.group_id == group.pk for c in children),
              f"group={group.pk} children={res['children']}")
        check("M06 小题的题型各自跟随小问（ANALYSIS / CALCULATION）",
              [c.type for c in children] == ["ANALYSIS", "CALCULATION"],
              str([c.type for c in children]))
        check("M07 组内序号 1/2，题干与原文逐字一致",
              [c.group_seq for c in children] == [1, 2]
              and children[1].stem_text == "计算该机构的自由度。",
              f"{[c.group_seq for c in children]} / {children[1].stem_text}")
        check("M08 材料图进题组、小问图落回该小问的 STEM",
              group.figure_asset_ids == [asset.pk]
              and children[1].images.filter(attach_point="STEM").count() == 1,
              f"figures={group.figure_asset_ids}")
        q.refresh_from_db()
        check("M09 原整题被软删且清空小问（不会既是整题又是小题）",
              q.deleted_at is not None and q.sub_questions == []
              and q.sub_count == 0, f"deleted={q.deleted_at is not None}")

        # M10 幂等：再拆一次要「跳过」而不是再建一套
        why = rb._blocker(q)
        check("M10 已回退的题再跑一次被跳过（幂等）",
              why is not None and "软删" not in why, str(why))

        transaction.set_rollback(True)

    check("M11 事务回滚后题组表行数复原（自建数据不留痕）",
          QuestionGroup.objects.count() == groups_before,
          f"{groups_before} → {QuestionGroup.objects.count()}")

    # ══════════════════════════════════════════════════════════
    #  S 组 · 阶段 0（2026-11-07）：列默认值、读取守卫、小问校验
    # ══════════════════════════════════════════════════════════
    with connection.cursor() as cur:
        cur.execute(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_name='question' AND column_name='sub_questions'")
        col_default = (cur.fetchone() or [""])[0] or ""
        cur.execute(
            "SELECT count(*) FROM question "
            "WHERE jsonb_typeof(sub_questions) <> 'array'")
        bad_rows = cur.fetchone()[0]

    check("S01 列默认值是 JSON 数组 `'[]'::jsonb`，不是字符串 `'\"[]\"'`",
          "[]" in col_default and col_default.strip() == "'[]'::jsonb",
          f"column_default={col_default!r}")
    check("S02 存量行里没有字符串形态的 `sub_questions`",
          bad_rows == 0, f"非数组行 {bad_rows} 条")

    with transaction.atomic():
        # S03 · 读取守卫：把一行写成字符串，读的时候必须抛，不许当列表
        victim = QuestionService.create_question(
            org_id=org.pk, course_id=course.pk, question_type="SHORT_ANSWER",
            stem_text="读取守卫用临时题：这条在回滚事务里，跑完即消失。",
            answer={"text": "x"}, created_by_id=author.pk,
            check_duplicate=False,
        )
        with connection.cursor() as cur:
            cur.execute(
                "UPDATE question SET sub_questions = %s::jsonb WHERE id = %s",
                ['"[]"', victim.pk],
            )
        raised = ""
        try:
            Question.objects.get(pk=victim.pk).sub_questions
        except ValueError as exc:
            raised = str(exc)
        check("S03 读到字符串形态立刻抛错（不静默当列表用）",
              "字符串而不是数组" in raised, raised[:60] or "没有抛错")

        # S04 · 小问超上限
        overflow = ""
        try:
            QuestionService.create_question(
                org_id=org.pk, course_id=course.pk, question_type="ANALYSIS",
                stem_text="小问上限反证用题干：这条也在回滚事务里。",
                answer={}, created_by_id=author.pk, check_duplicate=False,
                sub_questions=[
                    {"no": i, "stem_text": f"小问 {i}", "qtype": "SHORT_ANSWER",
                     "answer": {"text": "x"}} for i in range(1, 14)
                ],
            )
        except ValidationFailed as exc:
            overflow = str(exc.detail)
        check("S04 第 13 个小问报 SUB_OVERFLOW（不许静默降级挂点）",
              "SUB_OVERFLOW" in overflow, overflow[:60] or "没有拦住")

        # S05 · 整题答案由小问派生（形状供 `answer_text_of` 直接用）
        multi = QuestionService.create_question(
            org_id=org.pk, course_id=course.pk, question_type="DRAWING",
            stem_text="识读图 1 所示零件图，回答下列问题（回滚事务内自建）。",
            answer={}, created_by_id=author.pk, check_duplicate=False,
            sub_questions=[
                {"no": 1, "stem_text": "该零件属于轴类零件。", "qtype": "TRUE_FALSE",
                 "answer": {"value": True}},
                {"no": 2, "stem_text": "φ40 的极限偏差。", "qtype": "SHORT_ANSWER",
                 "answer": {"text": "+0.025"}},
            ],
        )
        check("S05 父题 answer 由小问派生，answer_text 是 `(1)…(2)…`",
              multi.sub_count == 2
              and multi.answer == {"sub": {"1": "正确", "2": "+0.025"}}
              and multi.answer_text == "(1) 正确\n(2) +0.025",
              f"{multi.answer} / {multi.answer_text!r}")
        check("S06 小问题型各自独立，父题题型不被某个小问改写",
              multi.type == "DRAWING"
              and [s["qtype"] for s in multi.sub_questions]
              == ["TRUE_FALSE", "SHORT_ANSWER"],
              f"type={multi.type}")

        # S07 · 同一张零件图、不同小问 = 两道题（不许判重复）
        same_stem_dup = ""
        try:
            QuestionService.create_question(
                org_id=org.pk, course_id=course.pk, question_type="DRAWING",
                stem_text=multi.stem_text, answer={},
                created_by_id=author.pk, check_duplicate=True,
                sub_questions=[
                    {"no": 1, "stem_text": "该零件的材料是什么？",
                     "qtype": "SHORT_ANSWER", "answer": {"text": "45 钢"}},
                ],
            )
        except ZfError as exc:
            same_stem_dup = str(exc.detail)
        check("S07 同一材料题干 + 不同小问不算重复（识读零件图的常态）",
              not same_stem_dup, same_stem_dup[:60])

        # S08 · 真正的重复仍要拦住（材料与小问都一致）
        real_dup = ""
        try:
            QuestionService.create_question(
                org_id=org.pk, course_id=course.pk, question_type="DRAWING",
                stem_text=multi.stem_text, answer={},
                created_by_id=author.pk, check_duplicate=True,
                sub_questions=[
                    {"no": 1, "stem_text": "该零件属于轴类零件。",
                     "qtype": "TRUE_FALSE", "answer": {"value": True}},
                    {"no": 2, "stem_text": "φ40 的极限偏差。",
                     "qtype": "SHORT_ANSWER", "answer": {"text": "+0.025"}},
                ],
            )
        except ZfError as exc:
            real_dup = str(exc.detail)
        check("S08 材料与小问都一致时仍判重复", "重复" in real_dup,
              real_dup[:60] or "没有拦住")

        transaction.set_rollback(True)

    # ══════════════════════════════════════════════════════════
    #  C 组 · 切题层（2026-11-07 阶段 B）：纯函数，不碰库
    # ══════════════════════════════════════════════════════════
    from apps.ingest.pipeline import (  # noqa: E402
        _extract_group_blocks,
        _host_type_of_block,
        normalize_item,
    )

    lines = [
        "三、分析、作图、计算题（本大题共3 小题，共40 分）",
        "识读零件图，回答下列问题。",
        "（1）该零件属于哪一类零件？",
        "（2）φ40 的极限偏差是多少？",
        "（3）写出该零件的表面粗糙度要求。",
    ]
    _kept, _pages, _ys, _bbs, _orig, blocks = _extract_group_blocks(
        lines, [1] * len(lines))
    check("C01 切题把「材料 + (1)(2)(3)」摘成 1 个整题块（不是 4 块）",
          len(blocks) == 1 and blocks[0].get("kind") == "group",
          f"blocks={[b.get('kind') for b in blocks]}")
    kids = blocks[0].get("children") or [] if blocks else []
    check("C02 整题块里 3 个小问，序号 1..3",
          [k.get("printed_seq") for k in kids] == [1, 2, 3],
          str([k.get("printed_seq") for k in kids]))
    check("C03 材料没把小问吞进去（第一问仍在 children 里）",
          "该零件属于哪一类零件" not in str(blocks[0].get("stem")),
          repr(str(blocks[0].get("stem"))[:50]))

    # ★ 同一大题标题下，材料说「识读零件图」就是作图题，不被标题里的「计算」顶掉
    host = _host_type_of_block({
        "stem": str(blocks[0].get("stem") or ""),
        "group_kind": str(blocks[0].get("group_kind") or ""),
    })
    check("C04 材料写「识读零件图」→ 宿主 DRAWING（标题写的是计算题）",
          host == "DRAWING",
          f"标题类型={blocks[0].get('group_kind')} 判出={host}")

    # ★ 一行两个子问：各拿半幅 bbox（否则两张图都判给第一个空）
    two_line = ["四、分析题", "如图 1 所示机构。",
                "（1）读数______          （2）读数______"]
    _k2, _p2, _y2, _b2, _o2, blocks2 = _extract_group_blocks(
        [ln for ln in two_line if ln], [1] * 3,
        [100.0] * 3,
        [[40.0, 90.0, 560.0, 100.0] for _ in range(3)])
    kids2 = (blocks2[0].get("children") if blocks2 else []) or []
    b0 = kids2[0].get("bbox") if kids2 else None
    b1 = kids2[1].get("bbox") if len(kids2) > 1 else None
    check("C05 一行两个子问各拿半幅 bbox（不共用整行）",
          len(kids2) == 2 and b0 and b1 and float(b0[2]) <= float(b1[0]) + 1,
          f"{b0} / {b1}")

    # ★ 白名单式返回：`normalize_item` 不登记 `sub_questions` 就等于整题丢失
    nm = normalize_item({"seq": 1, "stem_text": "材料", "kind": "multi",
                         "sub_questions": [{"no": 1, "stem_text": "x"}]})
    check("C06 `normalize_item` 保留 `sub_questions`（不静默丢弃）",
          nm.get("sub_questions") == [{"no": 1, "stem_text": "x"}],
          repr(nm.get("sub_questions")))

    # ══════════════════════════════════════════════════════════
    #  A 组 · AI 生题的整题解析（2026-11-07）：纯函数，不碰库
    # ══════════════════════════════════════════════════════════
    #
    # ★★ 这一组是「AI 生题支持新分析题」的护栏。schema 里加 `sub_questions`
    #   只解决「模型可能给」；`_normalize` 不读它，模型给了也白给 ——
    #   而「白给」不报错，表现只是「AI 生成的分析题永远是一段题干」。
    from apps.ai.generation import _normalize  # noqa: E402

    ai_raw = {
        "stem": "如图所示的曲柄摇杆机构，回答下列问题。",
        "sub_questions": [
            {"qtype": "TRUE_FALSE", "stem": "该机构存在死点位置。",
             "score": 3, "answer": {"value": True}},
            {"qtype": "SINGLE_CHOICE", "stem": "主动件是哪个构件？",
             "score": 4, "answer": {"value": "A"},
             "options": [{"label": "A", "content": "曲柄"},
                         {"label": "B", "content": "连杆"},
                         {"label": "C", "content": "摇杆"},
                         {"label": "D", "content": "机架"}]},
            {"qtype": "CALCULATION", "stem": "求极位夹角 θ。",
             "score": 5, "answer": {"text": "θ=30°"}},
        ],
    }
    norm = _normalize(ai_raw, question_type="ANALYSIS")
    subs_ai = norm.get("sub_questions") or []
    check("A01 AI 输出的小问被解析出来（3 问，序号 1..3）",
          [s["no"] for s in subs_ai] == [1, 2, 3],
          str([s.get("no") for s in subs_ai]))
    check("A02 小问的题型各自跟随模型（判断/单选/计算）",
          [s["qtype"] for s in subs_ai] == ["TRUE_FALSE", "SINGLE_CHOICE",
                                            "CALCULATION"],
          str([s.get("qtype") for s in subs_ai]))
    check("A03 主观小问的答案落 `text`（`answer_text_of` 只认这个键）",
          subs_ai and subs_ai[2]["answer"] == {"text": "θ=30°"},
          str(subs_ai[2]["answer"] if subs_ai else None))
    check("A04 有小问时顶层 `answer` 清空（父题答案由小问派生）",
          norm.get("answer") == {}, str(norm.get("answer")))

    # 反证一：非宿主题型（选择题）给了小问 → 报错，不许压成单问
    try:
        _normalize(
            {"stem": "x" * 10,
             "sub_questions": [{"qtype": "TRUE_FALSE", "stem": "a",
                                "score": 1, "answer": {"value": True}}]},
            question_type="SINGLE_CHOICE")
    except Exception as e:  # noqa: BLE001
        check("A05 选择题给了小问 → 报错（不把一题多问压成单问）",
              "不该带小问" in str(e), str(e)[:70])
    else:
        check("A05 选择题给了小问 → 报错（不把一题多问压成单问）",
              False, "没报错")

    # 反证二：小问题型不在白名单 → 报错
    try:
        _normalize(
            {"stem": "x" * 10,
             "sub_questions": [{"qtype": "ESSAY", "stem": "a", "score": 1,
                                "answer": {"text": "x"}}]},
            question_type="ANALYSIS")
    except Exception as e:  # noqa: BLE001
        check("A06 小问题型是论述题 → 报错（论述题没有一题多问形态）",
              "不在允许集合" in str(e), str(e)[:70])
    else:
        check("A06 小问题型是论述题 → 报错（论述题没有一题多问形态）",
              False, "没报错")

    # 反证三：小问配分为 0 → 报错（0 分的小问在卷面上没有意义）
    try:
        _normalize(
            {"stem": "x" * 10,
             "sub_questions": [{"qtype": "TRUE_FALSE", "stem": "a",
                                "score": 0, "answer": {"value": True}}]},
            question_type="ANALYSIS")
    except Exception as e:  # noqa: BLE001
        check("A07 小问配分为 0 → 报错", "必须大于 0" in str(e), str(e)[:70])
    else:
        check("A07 小问配分为 0 → 报错", False, "没报错")

    # 反证四：主观题答案必须是 `text` —— 落成 `value` 时 answer_text 恒空
    from apps.questionbank.answer_text import answer_text_of  # noqa: E402

    subj = _normalize({"stem": "简述四杆机构的类型。",
                       "answer": {"text": "曲柄摇杆、双曲柄、双摇杆"}},
                      question_type="SHORT_ANSWER")
    check("A08 主观题答案派生文本非空（键名写成 `text`）",
          answer_text_of("SHORT_ANSWER", subj["answer"]) == "曲柄摇杆、双曲柄、双摇杆",
          repr(answer_text_of("SHORT_ANSWER", subj["answer"])))

    # ══════════════════════════════════════════════════════════
    #  G 组 · 整题走通「组卷 → 定稿快照 → 逐问录分」（2026-11-07）
    # ══════════════════════════════════════════════════════════
    #
    # ★★ 这一组补的是**下游**：前面 S/A 组只证明「小问能建、能解析」，
    #   但老师在题库里建好整题之后要能组卷、考完要能按小问给分。
    #   这条链路上每一环都可能「东西还在、路径断了」：
    #     · 组卷快照只抄了 `answer_text`（`(1)…(2)…` 那段文字）→ 判分没数据；
    #     · 定稿时从题库重读（`_build_snapshot(it.question)`）→ 快照被覆盖成
    #       旧结构，而 `_item_subs()` 又「快照优先」，于是静默少算小问；
    #     · `enter_manual_score` 只收整题分 → 学情按小问聚合永远为空。
    #   三者都不报错，所以必须有断言盯着。
    from datetime import timedelta  # noqa: E402
    from decimal import Decimal  # noqa: E402

    from django.utils import timezone as _tz  # noqa: E402

    from apps.assignment.models import Assignment  # noqa: E402
    from apps.assignment.services import AssignmentService  # noqa: E402
    from apps.grading.models import ScoreResult  # noqa: E402
    from apps.grading.services import GradingService  # noqa: E402
    from apps.org.models import Classroom  # noqa: E402
    from apps.paper.models import Paper, PaperItem  # noqa: E402
    from apps.paper.services import PaperService  # noqa: E402

    papers_before = Paper.objects.count()
    items_before = PaperItem.objects.count()
    assigns_before = Assignment.objects.count()
    scores_before = ScoreResult.objects.count()
    classes_before = Classroom.objects.count()

    with transaction.atomic():
        # ── 1. 一道两问整题入题库并审核通过 ──
        # 配分 3 + 5 = 8，后面卷面必须给 8：**整题分与小问之和不等**时，
        # 逐问全给满就会撞「超过该题配分」，而报错信息不会提示是这个原因。
        gq = QuestionService.create_question(
            org_id=org.pk, course_id=course.pk, question_type="ANALYSIS",
            # ★ 题干里**不能**出现「如图」：`usable_for_paper()` 会判
            #   「题干提到图但无图」而拦住入卷（题 14063 实测就是这条）。
            #   本组验的是整题结构，不该被配图门禁挡在门外。
            stem_text="（G 组自建）某四杆机构，回答下列问题。",
            answer={}, source_type="TEACHER_INPUT", created_by_id=author.pk,
            check_duplicate=False,
            sub_questions=[
                {"no": 1, "stem_text": "该机构存在死点位置。",
                 "qtype": "TRUE_FALSE", "score": 3,
                 "answer": {"value": True}},
                {"no": 2, "stem_text": "求极位夹角 θ。",
                 "qtype": "SHORT_ANSWER", "score": 5,
                 "answer": {"text": "θ=30°"}},
            ],
        )
        QuestionService.approve_question(
            org_id=org.pk, question_id=gq.pk, operator_id=author.pk,
            reason="G 组自建整题")

        # ── 2. 组卷（DRAFT）并验快照 ──
        paper = PaperService.create_paper(
            org_id=org.pk, course_id=course.pk,
            title="（G 组自建）整题组卷验卷", purpose="QUIZ",
            created_by_id=author.pk)
        items = PaperService.add_questions(
            org_id=org.pk, paper_id=paper.pk,
            items=[{"question_id": gq.pk, "score": 8}],
            operator_id=author.pk)
        snap = (items[0].snapshot_json or {}) if items else {}
        snap_subs = snap.get("sub_questions") or []
        check("G01 组卷快照带齐 2 个小问（不是只抄一段 answer_text）",
              len(snap_subs) == 2
              and [s.get("no") for s in snap_subs] == [1, 2],
              f"subs={[s.get('no') for s in snap_subs]}")
        check("G02 快照里每问都有可判分数据（题型/答案/配分）",
              all(s.get("qtype") and s.get("answer") and s.get("score")
                  for s in snap_subs),
              str([{k: s.get(k) for k in ("qtype", "score")}
                   for s in snap_subs]))
        check("G03 快照带 `sub_scores` 映射（卷面配分的对账依据）",
              # ★ 值是 `'3.0'` 不是 `'3'`：`_snapshot_subs()` 先
              #   `str(s.get("score") or 0)`，而题库里存的是 `3.0`（Decimal 落
              #   JSON 前已字符串化）。按 `'3'` 断言会假红 —— 写成数值比较。
              snap.get("sub_scores") == {"1": "3.0", "2": "5.0"},
              str(snap.get("sub_scores")))

        # ── 3. 定稿：快照会被**重建成题库当前版**，小问必须还在 ──
        # ★ 这一条盯的是「定稿刷新把整题结构刷丢」，而 `_item_subs()`
        #   又是快照优先 —— 丢了的后果是判分静默少算一问。
        PaperService.finalize_paper(
            org_id=org.pk, paper_id=paper.pk, operator_id=author.pk,
            force=True, reason="G 组验整题链路（跳过排课与覆盖体检）")
        item = PaperItem.objects.for_org(org.pk).get(paper_id=paper.pk)
        fsnap_subs = (item.snapshot_json or {}).get("sub_questions") or []
        check("G04 定稿后快照仍带 2 个小问（刷新不丢结构）",
              len(fsnap_subs) == 2, f"{len(fsnap_subs)} 问")
        check("G05 `_item_subs()` 从快照取到 2 问且按 no 升序",
              [s["no"] for s in GradingService._item_subs(item)] == [1, 2],
              str([s["no"] for s in GradingService._item_subs(item)]))

        # ── 4. 建任务（草稿即可录分：`enter_manual_score` 不要求发布）──
        cls = Classroom.objects.create(
            org_id=org.pk, owner=author, name="（G 组）整题班",
            grade="2026", academic_year="2026-2027")
        now = _tz.now()
        asg = AssignmentService.create_assignment(
            org_id=org.pk, paper_id=paper.pk, classroom_id=cls.pk,
            title="（G 组）整题录分任务",
            start_at=now, end_at=now + timedelta(days=1),
            created_by_id=author.pk)

        # ── 5. 逐问录分：总分 = 各问之和，明细落 `score_points.subs` ──
        sr = GradingService.enter_manual_score(
            org_id=org.pk, assignment_id=asg.pk, student_id=author.pk,
            paper_item_id=item.pk, sub_scores={1: 2, 2: 3},
            operator_id=author.pk, reason="G 组逐问录分")
        pts = sr.score_points if isinstance(sr.score_points, dict) else {}
        check("G06 逐问录分（2+3）→ 整题 5 分",
              Decimal(str(sr.score)) == Decimal("5"),
              f"score={sr.score}")
        check("G07 明细落 `score_points.subs`（学情才能按小问聚合）",
              len(pts.get("subs") or []) == 2
              and [d["no"] for d in pts["subs"]] == [1, 2]
              and pts.get("subs_missing") == [],
              f"subs={pts.get('subs')} missing={pts.get('subs_missing')}")

        # ── 6. 反证：漏填的小问**点名**记下来，不静默按 0 算 ──
        # ★ 静默按 0 的后果：老师漏填第 (2) 问，学生丢 5 分，
        #   而界面上一分不差（总分就是这么算的），谁都不会发现。
        sr2 = GradingService.enter_manual_score(
            org_id=org.pk, assignment_id=asg.pk, student_id=author.pk,
            paper_item_id=item.pk, sub_scores={1: 2},
            operator_id=author.pk, reason="G 组漏填一问")
        pts2 = sr2.score_points if isinstance(sr2.score_points, dict) else {}
        check("G08 只填第 1 问 → 总分 2 且 `subs_missing=[2]`（点名不静默）",
              Decimal(str(sr2.score)) == Decimal("2")
              and pts2.get("subs_missing") == [2],
              f"score={sr2.score} missing={pts2.get('subs_missing')}")

        # ── 7. 反证：某问超配分 ──
        over = ""
        try:
            GradingService.enter_manual_score(
                org_id=org.pk, assignment_id=asg.pk, student_id=author.pk,
                paper_item_id=item.pk, sub_scores={1: 2, 2: 99},
                operator_id=author.pk)
        except ZfError as exc:
            over = f"{exc.zf_code} {exc.detail}"
        check("G09 第 2 问录 99 分（配分 5）→ 报错并带上限",
              "超过该问配分" in over and "5" in over, over[:80] or "没有拦住")

        # ── 8. 反证：整题分与各问之和不一致 ──
        inconsistent = ""
        try:
            GradingService.enter_manual_score(
                org_id=org.pk, assignment_id=asg.pk, student_id=author.pk,
                paper_item_id=item.pk, score=4, sub_scores={1: 2, 2: 3},
                operator_id=author.pk)
        except ZfError as exc:
            inconsistent = str(exc.detail)
        check("G10 整题分 4 与各问之和 5 不一致 → 报错（不许二选一静默）",
              "不一致" in inconsistent, inconsistent[:80] or "没有拦住")

        # ── 9. 反证：点名一个不存在的小问 ──
        # ★ 这一条盯「序号错位」：老师在界面上看到第 (2) 问，回传的却是
        #   `{3: …}`（比如删过一问又补一问留下的残留序号），若静默忽略，
        #   那一问的分数就**凭空消失**，而总分看上去是对的。
        no_sub = ""
        try:
            GradingService.enter_manual_score(
                org_id=org.pk, assignment_id=asg.pk, student_id=author.pk,
                paper_item_id=item.pk, sub_scores={3: 1},
                operator_id=author.pk)
        except ZfError as exc:
            no_sub = str(exc.detail)
        check("G11 不存在的第 3 问 → 报错并列出实际有几问",
              "第 3 问不存在" in no_sub, no_sub[:80] or "没有拦住")

        transaction.set_rollback(True)

    check("G12 回滚后试卷/卷面题/任务/评分/班级行数全部复原",
          Paper.objects.count() == papers_before
          and PaperItem.objects.count() == items_before
          and Assignment.objects.count() == assigns_before
          and ScoreResult.objects.count() == scores_before
          and Classroom.objects.count() == classes_before,
          f"paper {papers_before}→{Paper.objects.count()} "
          f"item {items_before}→{PaperItem.objects.count()} "
          f"asg {assigns_before}→{Assignment.objects.count()} "
          f"score {scores_before}→{ScoreResult.objects.count()} "
          f"class {classes_before}→{Classroom.objects.count()}")

    # ══════════════════════════════════════════════════════════════
    #  H 组 · 导入页「小问 AI 介入」的服务端行为（2026-11-07）
    #  只验源码文本不够：最容易坏的是「采纳成功但写错了对象 / 父题答案
    #  没跟着派生」，这两件事都不抛异常。
    # ══════════════════════════════════════════════════════════════
    from apps.ingest import ai_rewrite  # noqa: E402
    from apps.ingest.models import (  # noqa: E402
        IngestBatch, IngestBatchStatus, IngestItem, IngestItemStatus,
    )
    from apps.ingest.pipeline import derive_multi_answer  # noqa: E402

    ingest_items_before = IngestItem.objects.count()
    with transaction.atomic():
        batch = IngestBatch.objects.create(
            org_id=org.pk, created_by=author, source_type="PDF",
            purpose="BANK", status=IngestBatchStatus.REVIEWING,
            detected_count=1)
        seg = {
            "kind": "multi", "qtype": "ANALYSIS",
            "stem_text": "四杆机构材料", "options": [],
            "answer": {}, "answer_raw": "", "explanation": "",
            "node_id": None,
            "sub_questions": [
                {"no": 1, "stem_text": "求自由度 F", "qtype": "CALCULATION",
                 "options": [], "answer": {}, "score": 3,
                 "explanation_text": ""},
                {"no": 2, "stem_text": "有无死点", "qtype": "TRUE_FALSE",
                 "options": [{"label": "A", "content_text": "正确"},
                             {"label": "B", "content_text": "错误"}],
                 "answer": {}, "score": 2, "explanation_text": ""},
            ],
        }
        it = IngestItem.objects.create(
            org_id=org.pk, batch=batch, seq=1, raw_segment=seg,
            status=IngestItemStatus.PENDING)

        v1 = ai_rewrite._field_view(it, 1)
        check("H01 小问视图取的是第 1 问（不读父题题干/题型）",
              v1["stem_text"] == "求自由度 F"
              and v1["qtype"] == "CALCULATION",
              f"stem={v1['stem_text']!r} qtype={v1['qtype']!r}")
        check("H02 题级上下文保留（kind / 小问列表不被视图吞掉）",
              v1.get("kind") == "multi"
              and len(v1.get("sub_questions") or []) == 2)

        out_of_range = ""
        try:
            ai_rewrite._field_view(it, 9)
        except ZfError as exc:
            out_of_range = str(exc.detail)
        check("H03 不存在的第 9 问 → 报错并说清共几问",
              "共 2 问" in out_of_range, out_of_range or "没有拦住")

        r = ai_rewrite.apply_suggestion(
            item=it, kind="explanation", text="由自由度公式可得 F=1",
            user=author, sub_no=1)
        subs = it.raw_segment["sub_questions"]
        check("H04 采纳小问解析 → 只写第 1 问的 explanation_text",
              r["ok"] and subs[0].get("explanation_text") == "由自由度公式可得 F=1"
              and not subs[1].get("explanation_text")
              and it.raw_segment.get("explanation") == "",
              f"ok={r['ok']} sub1={subs[0].get('explanation_text')!r}")
        check("H05 ai_applied 台账记下 sub_no（可追溯是哪一问）",
              it.raw_segment["ai_applied"]["explanation:sub1"]["sub_no"] == 1)

        r2 = ai_rewrite.apply_suggestion(
            item=it, kind="stem", text="计算自由度 F",
            user=author, sub_no=1)
        subs = it.raw_segment["sub_questions"]
        check("H06 采纳小问题干 → 只改第 1 问，第 2 问一字不动",
              r2["ok"] and subs[0]["stem_text"] == "计算自由度 F"
              and subs[1]["stem_text"] == "有无死点",
              f"ok={r2['ok']} sub1={subs[0]['stem_text']!r}")

        r3 = ai_rewrite.apply_suggestion(
            item=it, kind="answer", text="A", user=author, sub_no=2)
        subs = it.raw_segment["sub_questions"]
        check("H07 采纳小问答案 → 按小问题型解析（判断题落布尔值）",
              r3["ok"] and subs[1]["answer"] == {"value": True},
              f"ok={r3['ok']} answer={subs[1]['answer']!r}")
        check("H08 父题答案由小问重新派生（不是旧的空串）",
              bool((it.raw_segment["answer"]["sub"] or {}).get("2"))
              and it.raw_segment["answer_raw"] == "",
              str(it.raw_segment["answer"])[:80])
        check("H09 采纳小问后状态标 EDITED（不许被重框静默覆盖）",
              it.status == IngestItemStatus.EDITED, str(it.status))

        r4 = ai_rewrite.apply_suggestion(
            item=it, kind="answer", text="B", user=author, sub_no=2)
        check("H10 同一问已有答案再采纳 → 拒绝且原答案一字未改",
              not r4["ok"] and r4["code"] == "AI_ANSWER_EXISTS"
              and it.raw_segment["sub_questions"][1]["answer"] == {"value": True},
              f"code={r4['code']}")

        valid_subs = [
            {"no": 1, "stem_text": "求自由度", "qtype": "CALCULATION",
             "options": [], "answer": {"text": "F=1"}, "score": 3,
             "explanation_text": "由公式可得"},
            {"no": 2, "stem_text": "有无死点", "qtype": "TRUE_FALSE",
             "options": [{"label": "A", "content_text": "正确"},
                         {"label": "B", "content_text": "错误"}],
             "answer": {"value": True}, "score": 2,
             "explanation_text": ""},
        ]
        validated = QuestionService._validate_sub_questions(
            "ANALYSIS", valid_subs)
        check("H11 入库白名单保留小问解析（不是静默丢字段）",
              validated[0].get("explanation_text") == "由公式可得"
              and "explanation_text" in validated[1],
              str(validated[0].get("explanation_text")))

        once, ans1 = derive_multi_answer(valid_subs)
        twice, ans2 = derive_multi_answer(once)
        check("H12 派生函数幂等（连跑两次结果一致）",
              once == twice and ans1 == ans2)

        transaction.set_rollback(True)

    check("H13 回滚后 IngestItem / IngestBatch 行数复原",
          IngestItem.objects.count() == ingest_items_before,
          f"{ingest_items_before}→{IngestItem.objects.count()}")

    print("-" * 60)
    print(f"PASS {PASS} / FAIL {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
