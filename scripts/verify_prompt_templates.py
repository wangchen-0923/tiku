"""提示词模板中心回归（U21）。

★★ 验的是「模板真的被用上了」，而不是「表里有 11 行数据」：

  ① 全部场景（= 任务数 - embed_text）全覆盖，每场景恰好 1 条 `ACTIVE`
  ② 用真实 payload 渲染，**变量缺失必须为 0**（模板笔误的照妖镜）
  ③ 机构模板优先于平台默认；机构只有 DRAFT 时回退平台
  ④ 编排器实际取到模板，`ai_call_log.prompt_version` 落库
  ⑤ 取不到模板时回退，且 `prompt_version` 记为 NULL（不是 0、不是 1）
  ⑥ seed 幂等：重跑不双发；改了内容不加 `--bump` 必须报冲突

★ 两种跑法::

    python scripts/verify_prompt_templates.py                 # 真 PG（默认 15433）
    python scripts/verify_prompt_templates.py --engine sqlite # 无库环境的逻辑自检

  ★ 全程包在一个事务里，**结束时整体回滚**——
    PG 模式下不会把测试用的机构/模板/调用日志留在开发库里。
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass


def _bootstrap(engine: str) -> str | None:
    sys.path.insert(0, r"D:\tiku\server")
    sys.path.insert(0, r"D:\tiku\.devdeps")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
    os.environ["ZF_CACHE"] = "locmem"
    tmp_path = None

    if engine == "sqlite":
        os.environ["ZF_DB_ENGINE"] = "sqlite"
        tmp_path = os.path.join(
            tempfile.gettempdir(), f"zf_prompt_selftest_{os.getpid()}.sqlite3"
        )
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    else:
        os.environ.pop("ZF_DB_ENGINE", None)
        os.environ["ZF_DB_HOST"] = "127.0.0.1"
        os.environ["ZF_DB_PORT"] = os.environ.get("ZF_DB_PORT", "15433")
        os.environ["ZF_DB_NAME"] = os.environ.get("ZF_DB_NAME", "zhifou")
        os.environ["ZF_DB_USER"] = os.environ.get("ZF_DB_USER", "zhifou")
        os.environ["ZF_DB_PASSWORD"] = os.environ.get("ZF_DB_PASSWORD", "zhifou")

    import django

    django.setup()

    if tmp_path:
        from django.db import connections

        connections.close_all()
        connections.databases["default"]["NAME"] = tmp_path
        assert connections["default"].settings_dict["NAME"] == tmp_path

    return tmp_path


PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        FAILED.append(label)
        print(f"  FAIL  {label}  {detail}")


#: 允许**不挂**术语表的场景。
#:
#: ★ 白名单而不是「随便空」，理由是口径不同而不是要求放松：
#:
#:   `proofread_ocr`（P1-1）按决策 3「不建术语表」——术语类纠错不进产品承诺。
#:   挂着术语表的校对会开始「统一用词」，而老师录的是**别人出的卷子**，
#:   用词不统一是那份卷子的原貌，不是错误。给它挂术语表，
#:   等于把「校对」变成了「按我的习惯改写」。
#:
#:   `polish_stem_style`（A3）同源理由：它的输入是**真题样本**，
#:   样本的价值就是它自己的原话。挂术语表会让模型一边学句式一边
#:   顺手把样本用词也「纠正」过去，改出来的题干反而离真题更远。
#:
#:   `optimize_explanation`（A4）的依据是 `kb_entries`（知识库条目），
#:   不是术语表。挂上会让解析去规范**引用原文**里的术语 ——
#:   而引用必须逐字照抄，改了就不是引用了。
#:
#:   `resegment_question`（第六轮第 7 项）的输入是**老师框住的那几行原文**，
#:   任务是「这些字分别属于哪个字段」，一个字都不许改。挂术语表会让它
#:   一边判归属一边顺手把「屈服极限」规范成「屈服强度」——而老师框的是
#:   原卷，改过的字就不是那份卷子了。与 `proofread_ocr` 同源理由。
#:   `resegment_vision`（2026-11-10 需求 4）是 `resegment_question` 的
#:   **视觉版**：同一件事（这块字分别属于哪个字段），只是多了看图。
#:   豁免理由逐字相同 —— 挂术语表它就会顺手把原卷用词改掉。
#:
#:   `format_fields`（2026-11-10 需求 2）只规范**写法**（标点 / 空格 /
#:   单位 / 公式 TeX），一个字都不许改写。术语表在这里反而危险：
#:   模型会拿「标准术语」去替换选项里老师的原话，而那正是它被要求
#:   「绝对不许做的事」。
GLOSSARY_EXEMPT_TASKS: frozenset[str] = frozenset({
    "proofread_ocr",
    "polish_stem_style",
    "optimize_explanation",
    "resegment_question",
    "resegment_vision",
    "format_fields",
})

#: 每个场景的**典型 payload 键**。
#:
#: ★ 这些键是业务代码调用时必须提供的契约。模板里引用了这里没有的键，
#:   线上就会渲染出 `{{xxx}}` 字面量——模型会把它当普通文本，
#:   症状是"输出质量莫名其妙变差"，从结果根本反推不出来。
#:   所以这张表同时也是**接口契约文档**，改模板时要对着它改。
SAMPLE_PAYLOAD: dict[str, dict] = {
    "ocr_question": {"subject": "机械基础", "payload": {"text": "1. 图示阶梯轴..."}},
    "extract_figures": {"subject": "机械制图", "payload": {"page": 1}},
    "verify_figure_binding": {
        "questions": [{"no": "1", "stem": "如图所示的阶梯轴"}],
        "figures": [{"figure_id": "p1-f1", "caption": "图1"}],
    },
    "tag_question": {
        "subject": "机械基础",
        "kb_entries": [{"node_id": 12, "node_name": "屈服强度"}],
        "payload": {"stem": "..."},
    },
    "polish_stem": {
        "subject": "机械基础",
        "payload": {"stem": "咱把这个件..."},
        "kb_entries": [{"id": 3, "content": "屈服强度：..."}],
    },
    # ★ A3：样例必须带 `style_samples` 与 `style_source` ——
    #   模板正文直接讲这两个键的语义（`GENERAL` 时要更保守）。
    #   样例只给空数组＋GENERAL，等于没证明「真题样本能进提示词」。
    "polish_stem_style": {
        "subject": "机械基础",
        "payload": {
            "stem_text": "45 钢中的 45 表示什么？",
            "question_type": "SINGLE_CHOICE",
            "options": [{"label": "A", "content_text": "含碳量 0.45%"},
                        {"label": "B", "content_text": "抗拉强度 450MPa"}],
            "style_samples": [
                "【2020 年市统考·第 3 题】下列关于 45 钢的说法，正确的是（  ）",
            ],
            "style_source": "EXAM",
        },
    },
    # ★ A4：两种 mode 都要能喂进去 —— 模板正文按 `mode` 分叉行为，
    #   样例给 OPTIMIZE（已有解析），因为那是更容易出错的一支（要保留原结论）。
    "optimize_explanation": {
        "subject": "机械基础",
        "payload": {
            "mode": "OPTIMIZE",
            "question_type": "SINGLE_CHOICE",
            "stem_text": "45 钢中的 45 表示什么？",
            "options": [{"label": "A", "content_text": "含碳量 0.45%"}],
            "answer_text": "A",
            "existing_explanation": "牌号数字表示平均含碳量。",
            "kb_entries": [
                {"entry_id": 7, "title": "钢的牌号", "content": "数字为含碳量万分之几"},
            ],
            "web_search": False,
        },
    },
    # ★ P1-1：校对场景的样例必须**带一个真的字形错**（末→未），
    #   否则「渲染后缺变量为 0」这条判据虽然绿，但它证明的是一个
    #   空壳场景能从表里取到模板 —— 那和「校对能力接上了」不是一回事。
    "proofread_ocr": {
        "subject": "机械基础",
        "field_label": "题干",
        # ★ `course_name` 必须在这个样例里：模板用 `{{course_name}}` 而不是
        #   `{{subject}}` —— 后者由模板行的 `subject` 字段供给，平台模板恒为空串。
        #   样例缺这个键，下面「渲染后缺变量为 0」那条就会红，而红的是样例不是模板。
        "course_name": "机械基础",
        "payload": {
            "text": "1. 图示阶梯轴的材料为 45 钢，求其屈服强度的符号。",
            "field": "stem",
            "truncated": False,
        },
    },
    # ★ 第六轮第 7 项：单题重切。输入是**老师框住的那一段行表**，
    #   不是整卷 —— 所以样例只需要「几行字」，不需要页信息。
    #   `course_name` 同样必须给：模板里写的是 `{{course_name}}`。
    "resegment_question": {
        "subject": "机械制图",
        "course_name": "机械制图",
        "payload": {
            "page": 3,
            "rect": [120.0, 340.0, 980.0, 520.0],
            "lines": [
                {"line_no": 1, "text": "41. 完成全剖左视图。（12 分）"},
                {"line_no": 2, "text": "A. 主视图  B. 俯视图"},
                {"line_no": 3, "text": "C. 左视图  D. 剖视图"},
            ],
            "truncated": False,
        },
    },
    # ★ 2026-11-10 需求 4：视觉版比文本版多用了 `{{page}}` / `{{rect}}`
    #   （提示词要告诉模型「你看的是卷面第几页的哪一块」）。
    #   `resegment.preview()` 传进来的 payload 本来就是**平铺**的
    #   （`course_name/page/rect/lines/truncated` 都在顶层），所以样例
    #   也必须平铺 —— 包一层 `"payload": {...}` 会让 `{{page}}` 判成缺失，
    #   而线上明明是有的（这张表的作用就是当契约文档用，包错了等于文档写错）。
    #   渲染出来的 PNG 走 `SanitizedPayload.images`，不进 payload 字典。
    "resegment_vision": {
        "subject": "机械制图",
        "course_name": "机械制图",
        "page": 3,
        "rect": [120.0, 340.0, 980.0, 520.0],
        "lines": [
            {"line_no": 1, "text": "41. 完成全剖左视图。（12 分）"},
            {"line_no": 2, "text": "A. 主视图  B. 俯视图"},
        ],
        "truncated": False,
    },
    # ★ 整页视觉识别的 user_prompt 只有一个 `{{prompt_text}}`。
    "ingest_page_vision": {
        "prompt_text": "第 1 页试卷图像（第 1/4 页），请识别本页全部正式试题。",
    },
    # ★ 2026-11-10 需求 2：格式规范只吃「选项 + 答案」，没有题干、
    #   没有知识库条目 —— 样例必须体现这一点，否则模板里写 `{{stem}}`
    #   也没人发现。键名与 `format_fields()` 实际传的 payload 一致（平铺）。
    "format_fields": {
        "subject": "机械基础",
        "course_name": "机械基础",
        "qtype": "SINGLE_CHOICE",
        "options": [
            {"label": "A", "text": "轴的直径为 80mm"},
            {"label": "B", "text": "轴的直径为 80 mm"},
        ],
        "answer": "a",
    },
    "calibrate_difficulty": {
        "subject": "机械基础",
        "payload": {"stem": "..."},
        "kb_entries": [{"id": 4, "content": "易混：屈服强度 vs 屈服极限"}],
    },    "design_distractors": {
        "subject": "机械基础",
        "stem": "屈服强度的符号是？",
        "answer": "ReL",
        "kb_entries": [{"id": 5, "content": "学生常把 Rm 当成 ReL"}],
    },
    "gen_explanation": {
        "subject": "机械基础",
        "payload": {"stem": "..."},
        "answer": "ReL",
        "kb_entries": [{"id": 1, "content": "..."}],
    },
    # ★ P1-B：反查的输入是「题干 + 选项」，**不含答案**
    "verify_answer": {
        "questions": [{
            "index": 1,
            "stem": "螺纹连接的自锁条件是？",
            "options": [{"label": "A", "content": "升角小于当量摩擦角"},
                        {"label": "B", "content": "升角大于当量摩擦角"}],
            "type": "SINGLE_CHOICE",
        }],
    },
    # ★ U32：错因判定读的是「学生写了什么」，前 11 个场景都没有这类输入
    "judge_error_tag": {
        "course_code": "JXJC",
        "question_type": "CALCULATION",
        "stem": "图示螺栓受 12kN 拉力，d1=10mm，求拉应力。",
        "answer": "σ = F/A ≈ 152.8 MPa",
        "student_answer": "σ = 12/(π×5²) = 0.153 MPa",
        "analysis": "先换算单位再代入 σ=F/A。",
    },
    # ★ P0-1：填空判等读「标准答案多种写法 + 学生答案」
    "fill_blank_equiv": {
        "course_code": "JXJC",
        "question_type": "FILL_BLANK",
        "stem": "写出 0.5 的分数表示。",
        "standard_answers": ["1/2", "二分之一"],
        "student_answer": "二分之一",
    },
    "grading_crop_transcribe": {
        "course_code": "JXJC",
        "question_type": "FILL_BLANK",
        "stem": "碳素结构钢约占钢总产量的百分比。",
        "standard_answers": ["70~80"],
    },
    "subjective_score_suggest": {
        "course_code": "JXJC",
        "question_type": "ANALYSIS",
        "stem": "分析带传动中打滑与疲劳失效的区别。",
        "max_score": "10",
        "score_points": [
            {"no": 1, "qtype": "SHORT_ANSWER", "max": "4",
             "answer": "打滑是过载引起的相对滑动，可恢复"},
            {"no": 2, "qtype": "SHORT_ANSWER", "max": "6",
             "answer": "疲劳失效是反复应力导致带体断裂，不可恢复"},
        ],
        "student_answer": "(1) 打滑就是皮带在带轮上滑动\n(2) 疲劳是带子断了",
    },
    "generate_question": {
        "subject": "机械基础",
        "difficulty_band": "MEDIUM",
        "question_type": "SINGLE",
        "count": 1,
        "kb_entries": [{"id": 1, "content": "..."}],
        "existing_questions": [],
    },
    "kb_cite": {
        "answer": "屈服强度符号为 ReL。",
        "kb_entries": [{"id": 1, "content": "..."}],
    },
    # ★ 2026-12-05：原文整理场景的样例必须带真实分片字段；
    #   缺 content_text 时模板渲染虽不报错（保留占位符），但证明不了链路。
    "normalize_kb_source": {
        "title": "机械基础·第一章",
        "part_no": 1,
        "part_total": 1,
        "content_text": "# 第一章 金属材料\n\n页眉：机械基础\n强度是材料抵抗变形和断裂的能力。",
    },
    "parse_kb_document": {"subject": "机械基础", "payload": {"text": "第一章..."}},
    # ★ 2026-12-06（方案 51）：依据出处重构卡正文；变量必须全给到。
    "reforge_kb_entry": {
        "subject": "机械基础",
        # ★ 平铺键：模板用 `{{title}}` 这类单变量，套一层 payload 会全部缺失
        "title": "钢的定义与含碳量分界",
        "entry_type": "CONCEPT",
        "node_names": "钢与铸铁的含碳量分界",
        "content": "含碳量小于 2.11% 的叫钢。",
        "sibling_titles": "铸铁的定义",
        "source_quotes": "[0] 含碳量小于 2.11% 的铁碳合金称为钢。",
        "entry_type_options": "CONCEPT / THEOREM / METHOD",
    },
    # 2026-12-19：match_kb_entry 在 PROMPT_SCENES 里，旧样例字典漏了它 → 渲染检查
    # KeyError 崩溃。键名必须与 entry_review._build_payload 一致（items/entries）。
    "match_kb_entry": {
        "subject": "机械基础",
        "items": "[S1] 判定：更新 E1「强度的定义」\n原文：强度是指材料抵抗变形和断裂的能力。",
        "entries": "[E1] CONCEPT | 强度的定义 | 强度是材料抵抗塑性变形或断裂的能力。",
    },
    # ★ 2026-12-06（方案 49 §B3）：知识库治理三场景的样例。
    #   每个样例必须把模板正文引用到的变量**都给到**，否则渲染会留残留占位符。
    #   ★ 注意：样例的键要**平铺**（`build_context` 把 payload 键提到顶层），
    #     套一层 `payload` 会让模板拿不到变量（实测：缺变量报 3 个）。
    "split_kb_boundary": {
        "subject": "机械基础",
        "pairs_text": (
            "### 第 1 对\n[前] 2.轴承的结构（12 字）\n首：2.轴承的结构\n尾：2.轴承的结构\n"
            "[后] 滚动轴承由内圈、外圈、滚动体和保持架组成…\n首：滚动轴承由…\n尾：…保持架。"
        ),
    },
    "mount_kb_block": {
        "subject": "机械基础",
        "card_title": "强度的定义与常用指标",
        "card_body": "强度是指金属材料在外力作用下抵抗永久变形和断裂的能力。",
        "candidates_text": (
            "[block_id=1] 页码 3 · 项目一 / 任务一 / 知识链接\n"
            "1）强度强度是指金属材料在静载荷作用下抵抗永久变形或断裂的能力。"
        ),
    },
    "revise_kb_source": {
        "subject": "机械基础",
        "course_name": "机械基础",
        "heading_path": "项目三 / 任务三 / 知识链接",
        "block_text": "安装时将内圈压人轴颈，切勿敲击外圈。009任务一分析二级齿轮减速器中轴的力学性能——金属材料的性能",
    },
    "plan_paper_blueprint": {
        "subject": "机械基础",
        "purpose": "DIAGNOSIS",
        "intent": "期中摸底测验，重点考查齿轮传动与金属材料强度",
        "total_count": 20,
        "total_score": 100,
        "supply_context": "单选 40 题，判断 25 题，填空 15 题",
        "mastery_context": "薄弱节点：渐开线齿轮啮合条件(0.42)",
    },
    "audit_paper_semantics": {
        "title": "机械基础期中诊断卷",
        "subject": "机械基础",
        "purpose": "DIAGNOSIS",
        "items_text": "1. [SINGLE_CHOICE] 标准直齿圆柱齿轮正确啮合的条件是（ ）\n2. [TRUE_FALSE] 模数越大，齿轮承载能力越强。",
    },
    "generate_variant_question": {
        "subject": "机械基础",
        "question_type": "SINGLE_CHOICE",
        "difficulty": "MEDIUM",
        "knowledge_nodes": "渐开线齿轮啮合条件",
        "stem": "一对标准直齿圆柱齿轮正确啮合的条件是（ ）",
        "options": "A. 模数相等且压力角相等 B. 齿数相等 C. 中心距相等 D. 分度圆相等",
        "answer": "A",
        "analysis": "标准直齿圆柱齿轮正确啮合条件为两轮模数相等、分度圆压力角相等。",
    },
    "explain_paper_design": {
        "title": "机械基础期中诊断卷",
        "subject": "机械基础",
        "purpose": "DIAGNOSIS",
        "blueprint_summary": "总题数 10 题，总分 100 分；覆盖 4 个知识点，中等难度占 60%。",
    },
}


def run() -> int:
    from django.core.management import call_command
    from django.db import transaction

    from apps.ai import prompts as P
    from apps.ai.prompt_baseline import BASELINES
    from apps.ai.prompts import PROMPT_SCENES, scene_key
    from apps.ai.routing import ALL_TASKS, CITATION_EXEMPT_TASKS

    with transaction.atomic():
        try:
            code = _run_checks(
                P, BASELINES, PROMPT_SCENES, scene_key, ALL_TASKS,
                CITATION_EXEMPT_TASKS, call_command,
            )
        finally:
            # ★ 整体回滚：测试造的机构、模板、调用日志一律不留
            transaction.set_rollback(True)
        return code


def _run_checks(
    P, BASELINES, PROMPT_SCENES, scene_key, ALL_TASKS,
    CITATION_EXEMPT_TASKS, call_command,
) -> int:
    from apps.ai.models import AIPromptTemplate, PromptTemplateStatus

    # ── 先确保有基线（事务内，随后一并回滚）──
    buf = io.StringIO()
    call_command("seed_prompt_templates", stdout=buf, verbosity=0)
    P.invalidate()

    # ══════════════════════════════════════════════════════
    print("== S1 场景覆盖与基线完整性 ==")

    expected = {scene_key(s) for s in PROMPT_SCENES}
    actives = AIPromptTemplate.objects.filter(
        org__isnull=True, status=PromptTemplateStatus.ACTIVE
    )
    have = set(actives.values_list("key", flat=True))

    check(f"{len(PROMPT_SCENES)} 个场景全覆盖", expected == have,
          f"缺 {sorted(expected - have)} 多 {sorted(have - expected)}")
    # ★ 判据改成**结构性**的：场景清单恒等于「全部任务 - embed_text」。
    #   原来写死 `== 12`，加第 13 个场景时它必然红 —— 而它红的原因
    #   不是「模板有问题」，是「这条断言自己过期了」。
    #   结构性判据在加场景时自动跟上，只有真的漏写场景才会红。
    check("场景数 == 全部任务 - embed_text",
          len(PROMPT_SCENES) == len(ALL_TASKS) - 1,
          f"{len(PROMPT_SCENES)} vs {len(ALL_TASKS)}-1")
    check(
        "场景清单 == ALL_TASKS - embed_text",
        set(PROMPT_SCENES) == (set(ALL_TASKS) - {"embed_text"}),
        f"差集 {sorted(set(PROMPT_SCENES) ^ (set(ALL_TASKS) - {'embed_text'}))}",
    )

    per_key = {}
    for row in actives:
        per_key.setdefault(row.key, []).append(row)
    check("每场景恰好 1 条 ACTIVE",
          all(len(v) == 1 for v in per_key.values())
          and len(per_key) == len(PROMPT_SCENES),
          str({k: len(v) for k, v in per_key.items() if len(v) != 1}))
    # ★★ 原判据是「全部 version == 1」，它隐含假设「基线从来没改过」。
    #    但改基线 + `--bump` 是**正常运维动作**（本轮就给
    #    `generate_question` 升到 v2 了）。从那一刻起这条断言必然红，
    #    而红的原因与被测行为毫无关系 —— 会让人误以为升版流程坏了，
    #    实际它工作得很好（v1 归档、v2 启用）。
    #
    #    真正要守的是：**ACTIVE 必须是该 key 的最新版本**。
    #    至于「seed 幂等、不会无端升版」，由本函数开头那次不带 `--bump`
    #    的 seed 调用守 —— 库与基线不一致时它直接抛错。
    all_rows = AIPromptTemplate.objects.filter(org__isnull=True)
    max_version: dict[str, int] = {}
    for r in all_rows:
        max_version[r.key] = max(max_version.get(r.key, 0), r.version)
    check(
        "ACTIVE 是该 key 的最新版本",
        all(r.version == max_version.get(r.key) for r in actives),
        str([(r.key, r.version, max_version.get(r.key))
             for r in actives if r.version != max_version.get(r.key)]),
    )
    check("key 与 task 自洽",
          all(r.key == scene_key(r.task) for r in actives),
          str([(r.key, r.task) for r in actives if r.key != scene_key(r.task)]))

    # ══════════════════════════════════════════════════════
    print("== S1b 知识库口径防漂移（文档 43 第八节）==")
    from apps.common.constants import KnowledgeEntryType

    by_task = {b["task"]: b for b in BASELINES}
    valid_types = {t.value for t in KnowledgeEntryType}
    # ★ 词边界扫描：`misconception` 里的 concept、`standard_answers` 里的
    #   standard 不是旧枚举；用 \b 才不会误伤。
    stale_re = re.compile(
        r"\b(kp_suggestions|PRINCIPLE|PROCEDURE|PARAMETER|FORMULA|SAFETY"
        r"|concept|principle|formula|procedure|standard|pitfall)\b"
    )
    stale: list[tuple[str, list[str]]] = []
    for r in actives:
        text = (
            (r.system_prompt or "") + " " + (r.user_prompt or "") + " "
            + json.dumps(r.kb_injection or {}, ensure_ascii=False)
        )
        hits = stale_re.findall(text)
        if hits:
            stale.append((r.task, hits))
    check("生效模板无旧字段/旧枚举", not stale, str(stale))
    bad_types = [
        (r.task, (r.kb_injection or {}).get("types"))
        for r in actives
        if r.task != "tag_question"  # 打标任务的 knowledge_node 是另一维
        and not set((r.kb_injection or {}).get("types") or []) <= valid_types
    ]
    check("kb_injection.types 全为后端 8 类", not bad_types, str(bad_types))
    from apps.knowledge.import_service import OUTPUT_SCHEMA as PARSE_SCHEMA
    from apps.questionbank.explain_service import OUTPUT_SCHEMA as EXPLAIN_SCHEMA
    check("拆条模板 Schema 与运行时同一口径",
          by_task["parse_kb_document"]["output_schema"] == PARSE_SCHEMA)
    check("解析模板 Schema 与运行时同一口径",
          by_task["gen_explanation"]["output_schema"] == EXPLAIN_SCHEMA)
    active_parse = next((r for r in actives if r.task == "parse_kb_document"), None)
    check("DB 生效拆条系统提示词 = baseline",
          active_parse is not None
          and (active_parse.system_prompt or "").strip()
          == (by_task["parse_kb_document"]["system_prompt"] or "").strip())

    # ══════════════════════════════════════════════════════
    print("\n== S2 模板内容质量 ==")

    rows = {r.task: r for r in actives}
    check("每条 system_prompt 足够具体（>100 字）",
          all(len(r.system_prompt) > 100 for r in actives),
          str([(r.task, len(r.system_prompt)) for r in actives
               if len(r.system_prompt) <= 100]))
    check("每条 user_prompt 都含变量占位符",
          all("{{" in r.user_prompt for r in actives),
          str([r.task for r in actives if "{{" not in r.user_prompt]))
    check("每条 output_schema 都有 properties",
          all(isinstance(r.output_schema, dict) and r.output_schema.get("properties")
              for r in actives),
          str([r.task for r in actives
               if not (isinstance(r.output_schema, dict)
                       and r.output_schema.get("properties"))]))
    check("每条 glossary 非空（白名单除外）",
          all(r.glossary for r in actives
              if r.task not in GLOSSARY_EXEMPT_TASKS),
          str([r.task for r in actives
               if not r.glossary and r.task not in GLOSSARY_EXEMPT_TASKS]))
    # ★ 反向也判：白名单里的场景**真的**是空的。
    #   否则白名单会慢慢变成「这条判据管不到的地方」，而不是「口径不同的例外」。
    check("白名单场景确实不挂术语表",
          all(not r.glossary for r in actives
              if r.task in GLOSSARY_EXEMPT_TASKS),
          str([r.task for r in actives
               if r.glossary and r.task in GLOSSARY_EXEMPT_TASKS]))
    check("glossary 的每条都是带说明的（>=10 字，不是单个同义词）",
          all(len(str(v)) >= 10 for r in actives for v in r.glossary.values()),
          str([(r.task, k) for r in actives
               for k, v in r.glossary.items() if len(str(v)) < 10]))

    # ★ 引用 kb_entries 的模板，kb_injection.top_k 必须 > 0：
    #   否则「模板里要求引用」但「检索阶段没注入任何条目」，
    #   模型只能凭空编引用——这是最危险的一种不一致。
    bad_kb = []
    for r in actives:
        if "{{kb_entries}}" in r.user_prompt:
            top_k = (r.kb_injection or {}).get("top_k", 0)
            if not top_k:
                bad_kb.append(r.task)
    check("引用 kb_entries 的模板都配了 top_k>0", not bad_kb, str(bad_kb))

    # ★ 反过来：不引用的不许乱配（否则白花检索开销与 token）
    over_kb = [
        r.task for r in actives
        if "{{kb_entries}}" not in r.user_prompt
        and (r.kb_injection or {}).get("top_k", 0)
    ]
    check("不引用知识库的模板 top_k 为 0", not over_kb, str(over_kb))

    check("system_prompt 不含内部字段名（payload.data / .images）",
          all("payload.data" not in r.system_prompt
              and "payload.images" not in r.system_prompt for r in actives),
          str([r.task for r in actives
               if "payload.data" in r.system_prompt
               or "payload.images" in r.system_prompt]))

    # ══════════════════════════════════════════════════════
    print("\n== R 渲染：变量缺失必须为 0 ==")

    all_missing: dict[str, tuple] = {}
    for task in PROMPT_SCENES:
        row = rows[task]
        ctx = P.build_context(
            task=task,
            payload_data=SAMPLE_PAYLOAD[task],
            output_schema=row.output_schema,
            glossary=row.glossary,
            few_shot=row.few_shot,
            extra={"org_name": "测试学校", "grade_band": row.grade_band,
                   "subject": row.subject},
        )
        rendered = P.render_template(row, ctx)
        if rendered.missing:
            all_missing[task] = rendered.missing
    check(f"{len(PROMPT_SCENES)} 个场景用典型 payload 渲染，缺变量为 0", not all_missing,
          str(all_missing))

    # 变量真的被替换了（不是原样留着）
    row = rows["polish_stem"]
    ctx = P.build_context(
        task="polish_stem", payload_data={"stem": "待润色文本"},
        output_schema=row.output_schema, glossary=row.glossary,
    )
    out, miss = P.render(row.user_prompt, ctx)
    check("{{payload}} 被替换成 JSON", "待润色文本" in out and "{{payload}}" not in out,
          out[:80])
    check("替换后无残留占位符", "{{" not in out or miss, f"miss={miss}")

    # 缺变量：不抛错 + 原样保留 + 记录
    out2, miss2 = P.render(
        "甲 {{has_this}} 乙 {{missing_this}}", {"has_this": "X"}
    )
    check("缺变量时保留占位符原样", "{{missing_this}}" in out2, out2)
    check("缺变量被记录", miss2 == ("missing_this",), str(miss2))
    check("已提供的变量正常替换", "X" in out2, out2)

    # ★ 中文变量名：正则不认，但**必须**被抓进 missing。
    #   否则运营在后台写 `{{题干}}` 会静默失效，只表现为"输出变差"。
    out_cn, miss_cn = P.render("题干：{{题干}}", {})
    check("中文占位符未被替换（语法不支持）", out_cn == "题干：{{题干}}", out_cn)
    check("中文占位符被抓进 missing（不静默）", miss_cn == ("题干",), str(miss_cn))

    # strict 模式必须抛
    try:
        P.render("{{no_such_var}}", {}, strict=True)
        check("strict 模式缺变量抛错", False, "未抛")
    except P.TemplateRenderError:
        check("strict 模式缺变量抛错", True)

    # 嵌套取值
    out3, miss3 = P.render("{{a.b.c}}", {"a": {"b": {"c": "深"}}})
    check("支持点号嵌套取值", out3 == "深" and not miss3, f"{out3} {miss3}")

    # 容器走 JSON 而非 Python repr
    out4, _ = P.render("{{d}}", {"d": {"k": "v", "n": None}})
    check("容器序列化为 JSON（双引号，非 repr）",
          '"k": "v"' in out4.replace(",", ", ") or '"k":"v"' in out4, out4)
    check("None 渲染为空串", P.render("[{{x}}]", {"x": None})[0] == "[]")

    # ══════════════════════════════════════════════════════
    print("\n== L 加载与优先级 ==")

    check("平台模板可加载",
          P.load_template(scene_key("polish_stem")) is not None)
    check("不存在的 key 返回 None",
          P.load_template("jxzc.secondary_vocational.不存在") is None)

    try:
        P.require_template("jxzc.secondary_vocational.不存在")
        check("require_template 抛 TemplateNotFound", False, "未抛")
    except P.TemplateNotFound:
        check("require_template 抛 TemplateNotFound", True)

    # 造一个机构，验证「机构优先」与「DRAFT 回退」
    from apps.org.models import Org, OrgType

    org = Org.objects.create(
        name="ZFTEST 提示词自检机构", short_name="ZFTESTP", type=OrgType.SCHOOL,
    )

    org_row = AIPromptTemplate.objects.create(
        org=org, key=scene_key("polish_stem"), task="polish_stem",
        system_prompt="机构版系统提示词" + "。说明" * 40,
        user_prompt="机构版 {{payload}}",
        output_schema={"type": "object", "properties": {"a": {"type": "string"}}},
        glossary={"甲": "机构的术语说明文本内容"},
        version=1, status=PromptTemplateStatus.ACTIVE,
    )
    P.invalidate(org_id=org.id)
    got = P.load_template(scene_key("polish_stem"), org_id=org.id)
    check("机构模板优先于平台默认", got is not None and got.pk == org_row.pk,
          f"got={getattr(got, 'pk', None)} want={org_row.pk}")

    # 机构只有 DRAFT → 回退平台
    AIPromptTemplate.objects.filter(pk=org_row.pk).update(
        status=PromptTemplateStatus.DRAFT
    )
    P.invalidate(org_id=org.id)
    fallback = P.load_template(scene_key("polish_stem"), org_id=org.id)
    check("机构只有 DRAFT 时回退平台默认",
          fallback is not None and fallback.org_id is None,
          f"org_id={getattr(fallback, 'org_id', None)}")

    # 缓存：改库后不 invalidate 仍读旧值
    AIPromptTemplate.objects.filter(pk=org_row.pk).update(
        status=PromptTemplateStatus.ACTIVE
    )
    cached = P.load_template(scene_key("polish_stem"), org_id=org.id)
    check("缓存期内仍读旧值（未失效前不回源）",
          cached is not None and cached.org_id is None,
          f"org_id={getattr(cached, 'org_id', None)}")
    P.invalidate(org_id=org.id)
    fresh = P.load_template(scene_key("polish_stem"), org_id=org.id)
    check("invalidate 后立即生效",
          fresh is not None and fresh.pk == org_row.pk,
          f"got={getattr(fresh, 'pk', None)}")

    # ══════════════════════════════════════════════════════
    print("\n== E 编排器端到端 ==")

    # ★ 必须先把 L 段造的机构模板删掉：否则编排器读到的是那条
    #   「机构版系统提示词」，而不是基线模板——断言会假失败。
    AIPromptTemplate.objects.filter(pk=org_row.pk).delete()
    P.invalidate(org_id=org.id)

    from apps.ai.base import AIRequest
    from apps.ai.masking import sanitize
    from apps.ai.orchestrator import AIOrchestrator, CallContext

    payload, mapping, fields = sanitize(
        {"stem": "自检题干：一段待润色的文字"}, persist_mapping=False,
    )
    req = AIRequest(
        task="polish_stem", prompt_template_key=scene_key("polish_stem"),
        payload=payload, org_id=org.id, teacher_id=None,
        idempotency_key="polish_stem:9001:1",
    )
    ctx = CallContext(org_id=org.id, mapping=mapping, field_names=fields)
    sys_p, usr_p = AIOrchestrator._build_prompts(req, ctx)

    check("编排器取到模板（system 含模板特征）",
          "语言层面" in sys_p or "润色" in sys_p, sys_p[:60])
    check("编排器返回的 user 提示词含实际输入",
          "自检题干" in usr_p, usr_p[:80])
    # ★ 不再写死 1：基线正常升版后生效版本可能是 2/3/4，
    #   断言要守的是「记下当前生效版本」这个行为。
    polish_active = AIPromptTemplate.objects.get(
        org__isnull=True,
        key=scene_key("polish_stem"),
        status=PromptTemplateStatus.ACTIVE,
    )
    check("ctx.prompt_version 记为生效版本",
          ctx.prompt_version == polish_active.version,
          f"got={ctx.prompt_version} want={polish_active.version}")

    # 无模板 → 回退 + version 为 None
    req_miss = AIRequest(
        task="polish_stem", prompt_template_key="jxzc.secondary_vocational.不存在",
        payload=payload, org_id=org.id, teacher_id=None,
        idempotency_key="polish_stem:9002:1",
    )
    ctx2 = CallContext(org_id=org.id, mapping=mapping, field_names=fields)
    sys_p2, _ = AIOrchestrator._build_prompts(req_miss, ctx2)
    check("无模板时回退最小提示词", "只输出 JSON" in sys_p2, sys_p2[:60])
    check("回退时 prompt_version 为 NULL（不是 0）",
          ctx2.prompt_version is None, str(ctx2.prompt_version))

    # 显式指定 system_prompt 优先
    ctx3 = CallContext(
        org_id=org.id, mapping=mapping, field_names=fields,
        system_prompt="调用方显式指定的提示词",
    )
    sys_p3, _ = AIOrchestrator._build_prompts(
        AIRequest(
            task="polish_stem", prompt_template_key=scene_key("polish_stem"),
            payload=payload, org_id=org.id,
        ),
        ctx3,
    )
    check("调用方显式指定时优先", sys_p3 == "调用方显式指定的提示词", sys_p3[:40])

    # ── 真跑一次，验证 prompt_version 落库 ──
    from apps.ai.models import AICallLog

    r = AIOrchestrator.invoke(
        AIRequest(
            task="polish_stem", prompt_template_key=scene_key("polish_stem"),
            payload=payload, org_id=org.id, teacher_id=None,
            idempotency_key="polish_stem:9003:1",
        ),
        ctx=CallContext(org_id=org.id, mapping=mapping, field_names=fields),
    )
    check("端到端调用成功", r.ok, f"status={r.status} err={r.error_message}")
    log = AICallLog.objects.filter(pk=r.call_log_id).first() if r.call_log_id else None
    check("ai_call_log.prompt_version 落库为生效版本",
          log is not None and log.prompt_version == polish_active.version,
          f"got={getattr(log, 'prompt_version', None)} "
          f"want={polish_active.version}")
    check("ai_call_log 记下了模板 key",
          log is not None and log.prompt_template_key == scene_key("polish_stem"),
          f"got={getattr(log, 'prompt_template_key', None)}")

    # ══════════════════════════════════════════════════════
    print("\n== G seed 幂等与版本管理 ==")

    before = AIPromptTemplate.objects.count()
    buf = io.StringIO()
    call_command("seed_prompt_templates", stdout=buf, verbosity=0)
    after = AIPromptTemplate.objects.count()
    check("重跑 seed 不新建任何行", after == before, f"{before} → {after}")
    # ★ 数字随场景数增长：写死成 11 时，加第 12 个场景这条会红，
    #   而它红的原因不是「seed 出问题」，是「这条断言自己过期了」。
    _want = f"跳过 {len(PROMPT_SCENES)}"
    check(f"重跑输出含「{_want}」", _want in buf.getvalue(),
          buf.getvalue()[-60:])

    # 改内容但不加 --bump → 必须报冲突且不改库
    row = AIPromptTemplate.objects.get(
        org__isnull=True, key=scene_key("calibrate_difficulty"),
        status=PromptTemplateStatus.ACTIVE,
    )
    original = row.system_prompt
    before_versions = list(
        AIPromptTemplate.objects
        .filter(org__isnull=True, key=scene_key("calibrate_difficulty"))
        .order_by("version")
        .values_list("version", "status")
    )
    latest_version = max(v for v, _ in before_versions)
    AIPromptTemplate.objects.filter(pk=row.pk).update(
        system_prompt=original + "（人为改动）"
    )
    P.invalidate()
    from django.core.management.base import CommandError

    try:
        call_command(
            "seed_prompt_templates", stdout=io.StringIO(), verbosity=0,
        )
        check("内容不一致且未加 --bump 时报冲突", False, "未抛 CommandError")
    except CommandError:
        check("内容不一致且未加 --bump 时报冲突", True)

    still = AIPromptTemplate.objects.get(pk=row.pk)
    check("报冲突时没擅自改库", still.system_prompt == original + "（人为改动）",
          still.system_prompt[-20:])

    # 加 --bump → 归档旧的、新建「当前版本 +1」
    call_command(
        "seed_prompt_templates", "--bump",
        stdout=io.StringIO(), verbosity=0,
    )
    P.invalidate()
    versions = list(
        AIPromptTemplate.objects
        .filter(org__isnull=True, key=scene_key("calibrate_difficulty"))
        .order_by("version")
        .values_list("version", "status")
    )
    check("--bump 后版本数 +1",
          len(versions) == len(before_versions) + 1,
          f"{before_versions} → {versions}")
    check("旧版本全部归档",
          all(st == PromptTemplateStatus.ARCHIVED
              for v, st in versions if v <= latest_version),
          str(versions))
    check("新版本启用",
          bool(versions) and versions[-1] == (latest_version + 1,
                                              PromptTemplateStatus.ACTIVE),
          str(versions))
    active_cnt = AIPromptTemplate.objects.filter(
        org__isnull=True, key=scene_key("calibrate_difficulty"),
        status=PromptTemplateStatus.ACTIVE,
    ).count()
    check("同 key 仍只有 1 条 ACTIVE", active_cnt == 1, str(active_cnt))

    # 基线缺场景必须报错
    import apps.ai.prompt_baseline as pb
    import apps.ai.management.commands.seed_prompt_templates as seed_mod

    saved = pb.BASELINES
    seed_mod.BASELINES = saved[:-1]
    try:
        call_command("seed_prompt_templates", stdout=io.StringIO(), verbosity=0)
        check("基线缺场景时报错", False, "未抛 CommandError")
    except CommandError:
        check("基线缺场景时报错", True)
    finally:
        seed_mod.BASELINES = saved

    print(f"\n{'=' * 46}\nPASS {PASS} / FAIL {FAIL}")
    if FAILED:
        print("失败项：")
        for f in FAILED:
            print("  -", f)
    return 0 if FAIL == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=["pg", "sqlite"], default="pg")
    args = ap.parse_args()

    tmp = _bootstrap(args.engine)
    if args.engine == "sqlite":
        from django.core.management import call_command

        print("== 迁移到临时 sqlite 库 ==")
        call_command("migrate", verbosity=0, interactive=False)
        print("  迁移完成")

    try:
        return run()
    finally:
        if tmp and os.path.exists(tmp):
            from django.db import connections

            connections.close_all()
            try:
                os.remove(tmp)
            except PermissionError:  # pragma: no cover
                print(f"  （临时库未能删除，可手动清理：{tmp}）")


if __name__ == "__main__":
    sys.exit(main())
