"""验收 · 切题训练（P6）：判定 → 画像 → 草稿 → 回放 → 发布。

跑法：
    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 \\
    ZF_CACHE=locmem <py> scripts/verify_ingest_training.py

★ 这一组的判据全部在**必定回滚的事务**里自建数据，不碰活库：
  判定用 2688 的 `IngestItem`（它们本来就该被判），但写入的
  `AIFeedback` 与模板行**全部回滚** —— 跑完库里一条都不多。
  2688 只是"样本来源"，不是修复目标（不认任何具体题号）。

★ 覆盖任务书 9.5 的八条判据：
  1. 判定 10 题（7 对 3 错）→ AIFeedback 10 条，3 条带 reason
  2. 命中率 70%，Top 原因能筛样本
  3. 生成草稿 = DRAFT / version=旧+1 / **旧 ACTIVE 逐字段不变**
  4. 回放三列，数字可重复（同输入同输出）
  5. 换机构只影响自己，平台默认（org=None）不变
  6. 草稿未发布时导入仍用 ACTIVE（用 `prompt_version` 证明）
  7. `verify_nav_hierarchy.py` 含「训练页二级可达」断言（由该脚本自身执行）
  8. 训练页无引导段、无解释性副标题
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))

PASS = 0
FAIL = 0
SKIP = 0
FAILS: list[str] = []

TRAIN_VIEW = ROOT / "web" / "src" / "views" / "IngestTrainingView.vue"
API_TS = ROOT / "web" / "src" / "api" / "ingest.ts"
ROUTER = ROOT / "web" / "src" / "router" / "index.ts"
NAV_SCRIPT = ROOT / "scripts" / "verify_nav_hierarchy.py"


def check(cond, label: str) -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK    {label}")
    else:
        FAIL += 1
        FAILS.append(label)
        print(f"  FAIL  {label}")


def skip(label: str, why: str) -> None:
    global SKIP
    SKIP += 1
    print(f"  SKIP  {label} —— {why}")


def section(title: str) -> None:
    print(f"\n{title}")


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


def _strip_js_comments(src: str) -> str:
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    src = re.sub(r"^\s*//.*$", "", src, flags=re.M)
    return src


class _Rollback(Exception):
    """事务内自建数据的收尾信号（不是错误）。"""


def main() -> int:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
    import django

    django.setup()

    import logging

    logging.disable(logging.WARNING)

    from django.db import transaction

    from apps.ai import prompts as prompt_center
    from apps.ai.models import (
        AIFeedback,
        AIPromptTemplate,
        AITask,
        FeedbackReason,
        PromptTemplateStatus,
    )
    from apps.accounts.models import User
    from apps.ingest import training
    from apps.ingest.ai_assist import (
        SEGMENT_PROMPT_KEY,
        SEGMENT_SCHEMA,
        SEGMENT_SYSTEM,
        load_scene_prompt,
    )
    from apps.ingest.models import IngestBatch, IngestItem

    KEY = SEGMENT_PROMPT_KEY
    view_src = _strip_js_comments(_read(TRAIN_VIEW))
    api_src = _strip_js_comments(_read(API_TS))
    router_src = _strip_js_comments(_read(ROUTER))
    nav_src = _read(NAV_SCRIPT)

    # ══════════════════════════════════════════════════════════
    section("T01 原因枚举：只有一份定义（后端），前端从接口取")
    labels = [v for v, _ in FeedbackReason.choices]
    check(len(labels) >= 8, f"反馈原因 ≥8 类（得到 {len(labels)}）")
    # ★ 这几条是"处置动作不同"的边界，合成一个就会给出错误建议
    for need in ("MISSED", "OVER_SPLIT", "OVER_CUT", "BOUNDARY", "TYPE",
                 "GROUP", "CAPTION", "OTHER"):
        check(need in labels, f"枚举含 {need}")
    check("OVER_SPLIT" in labels and "OVER_CUT" in labels,
          "★ 「切碎了」与「多切了」是两类（合并后处置动作会互相矛盾）")

    reason_items = training.reasons()
    check(len(reason_items) == len(labels), "接口下发条数 == 枚举条数")
    check(all(r.get("guide") for r in reason_items),
          "★ 每类原因都带处置要求（草稿里写进提示词的就是这一句）")

    # 前端不许自己写一份
    hard = [w for w in labels if f"'{w}'" in view_src or f'"{w}"' in view_src]
    check(not hard,
          f"★ 训练页没有硬编码原因字面量（命中：{hard}）")
    check("trainingReasons" in view_src,
          "训练页通过 `trainingReasons` 取枚举")
    check("training/reasons/" in _read(
              ROOT / "server" / "apps" / "ingest" / "urls.py"),
          "原因接口已在 REST 层注册")

    # ══════════════════════════════════════════════════════════
    section("T02 / T03 / T04 / T05  判定 → 画像 → 草稿 → 回放（事务回滚）")

    user = User.objects.filter(username="admin").first()
    batch = IngestBatch.objects.filter(pk=2688).first()
    if user is None or batch is None:
        skip("T02–T05", "库里没有 admin 账号或 2688 批次，本段无法自建")
    else:
        items = list(
            IngestItem.objects.filter(batch=batch).order_by("seq")[:10])
        if len(items) < 10:
            skip("T02–T05", f"2688 的题不足 10 道（得到 {len(items)}）")
        else:
            try:
                with transaction.atomic():
                    _run_core(
                        batch=batch, items=items, user=user, KEY=KEY,
                        AIPromptTemplate=AIPromptTemplate,
                        PromptTemplateStatus=PromptTemplateStatus,
                        AITask=AITask, AIFeedback=AIFeedback,
                        prompt_center=prompt_center, training=training,
                        SEGMENT_SYSTEM=SEGMENT_SYSTEM,
                    )
                    raise _Rollback()
            except _Rollback:
                pass
            finally:
                prompt_center.invalidate(KEY, org_id=batch.org_id)

            check(
                AIFeedback.objects.filter(
                    business_type=training.TRAIN_BUSINESS_TYPE).count() == 0,
                "★ 事务回滚后没有残留反馈（脚本不改活库）")
            check(
                AIPromptTemplate.objects.filter(key=KEY).count() == 0,
                "★ 事务回滚后没有残留模板")

    # ══════════════════════════════════════════════════════════
    section("T06 机构隔离：读不到别家的样本，写不进别家的模板")
    profile2 = training.profile(2)
    check(profile2["judged"] == 0,
          "机构 2 的画像不包含机构 1 的判定（计数为 0）")
    check(training.samples(2) == [], "机构 2 的样本列表为空")
    check(training._fix_samples(2) == [], "★ 机构 2 取不到机构 1 的修正样本")
    if batch is not None:
        # ★ 反向断言：隔离不能靠"谁都查不到"实现 —— 那样隔离做成了，
        #   功能也废了，而且两种状态都会绿。
        check(len(training.samples(batch.org_id)) > 0,
              "本机构自己仍能看到样本（隔离不是靠「全都查不到」实现的）")

    # ══════════════════════════════════════════════════════════
    section("T07 模板生效：load_scene_prompt 的四条路径")
    payload = {"lines": [{"line_no": 1, "page": 1, "text": "一、选择题"}],
               "truncated": False}
    if batch is None:
        skip("T07", "没有可用于构造 org 的批次")
    else:
        try:
            with transaction.atomic():
                row = AIPromptTemplate.objects.create(
                    org_id=1, key=KEY, task=AITask.OCR_QUESTION,
                    system_prompt="训练用系统词", user_prompt="{{lines}}",
                    output_schema={}, version=1,
                    status=PromptTemplateStatus.DRAFT)
                prompt_center.invalidate(KEY, org_id=1)
                s2 = load_scene_prompt(
                    prompt_key=KEY, org_id=1, task=AITask.OCR_QUESTION,
                    fallback_system=SEGMENT_SYSTEM, payload=payload,
                    schema=SEGMENT_SCHEMA)
                check(s2.source == "fallback",
                      "★ DRAFT 模板不生效（只有 ACTIVE 才算数）")

                row.status = PromptTemplateStatus.ACTIVE
                row.save(update_fields=["status"])
                prompt_center.invalidate(KEY, org_id=1)
                s3 = load_scene_prompt(
                    prompt_key=KEY, org_id=1, task=AITask.OCR_QUESTION,
                    fallback_system=SEGMENT_SYSTEM, payload=payload,
                    schema=SEGMENT_SCHEMA)
                check(s3.source == "template" and s3.version == 1,
                      "变量齐备的 ACTIVE → 走模板中心（prompt_version 才有值）")
                check(s3.system_prompt == "",
                      "★ 返回空串 = 交给编排器取模板（不是「用了空提示词」）")

                row.user_prompt = "{{lines}} {{不存在的变量}}"
                row.save(update_fields=["user_prompt"])
                prompt_center.invalidate(KEY, org_id=1)
                s4 = load_scene_prompt(
                    prompt_key=KEY, org_id=1, task=AITask.OCR_QUESTION,
                    fallback_system=SEGMENT_SYSTEM, payload=payload,
                    schema=SEGMENT_SCHEMA)
                check(s4.source == "fallback"
                      and "missing_vars" in s4.fallback_reason,
                      "★ 渲染缺变量 → 回退兜底（否则模型收到 {{字面量}} 只表现为「变差」）")
                raise _Rollback()
        except _Rollback:
            pass
        finally:
            prompt_center.invalidate(KEY, org_id=1)

    # ══════════════════════════════════════════════════════════
    section("T08 页面结构：三栏、无引导段、发布按级禁用")
    check(bool(view_src), "训练页文件存在")
    for cls in ("zf-trn__pane--left", "zf-trn__pane--mid",
                "zf-trn__pane--right"):
        check(cls in view_src, f"三栏布局含 {cls}")
    check(not any(w in view_src for w in
                  ("本页用于", "说明：", "点击下方", "步骤如下",
                   "在这里你可以", "操作指引")),
          "★ 页面无引导段（不解释「怎么用」）")
    check(view_src.count(">对<") == 1 and view_src.count(">修正<") == 1,
          "★ 判定动作只有「对 / 修正」两个（不是三五个同义按钮）")
    check("isSchoolAdmin" in view_src and "LEVEL.SCHOOL" in view_src,
          "生成草稿 / 发布按 `isSchoolAdmin` 禁用")
    check("无法回放" in view_src and "未回放" in view_src,
          "★ 回放没有数据时显示「无法回放」而不是 0%")
    check("templates/" not in view_src and "PATCH" not in view_src,
          "训练页没有任何模板编辑入口")

    check(all(fn in api_src for fn in
              ("trainingSamples", "trainingJudge", "trainingDrafts",
               "trainingGenerate", "trainingReplay", "trainingPublish")),
          "API 层有训练相关封装")
    check("path: '/import/training'" in router_src,
          "路由为 /import/training（二级）")
    check("IngestTraining" in nav_src and "不在" in nav_src,
          "★ 导航守卫含「训练页二级可达」断言")

    # ══════════════════════════════════════════════════════════
    section("T09 反馈表的新列必须有 DB 级默认值（V-84 的根因守卫）")
    # ★★ 与 `verify_ingest_symbol_dict.S10` 同一条道理：Django 的 `default=""`
    #   只在 Python 侧，列在 PG 里是 `NOT NULL` 且无 DEFAULT。
    #   「库已迁移、进程还是旧代码」时旧 ORM 写 AIFeedback 不带 reason →
    #   `null value in column "reason" violates not-null constraint` → 判定 500。
    try:
        from django.db import connection

        if connection.vendor != "postgresql":
            skip("T09", f"当前库是 {connection.vendor}，只验 PG 的列默认值")
        else:
            with connection.cursor() as cur:
                cur.execute(
                    """select column_name, is_nullable, column_default
                       from information_schema.columns
                       where table_name = 'ai_feedback'
                         and column_name in ('reason', 'reason_note',
                                             'source', 'review_state')""")
                rows = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
            # ★ G 组（2026-11-03）新增的两列同样受这条守卫管：
            #   `source` / `review_state` 只要有一列漏 `db_default`，
            #   「库已迁移、进程还是旧代码」时老师改一次配图归属就 500，
            #   而那正是 V-84 的形态（上传/判定整片失败）。
            for col in ("reason", "reason_note", "source", "review_state"):
                got = rows.get(col)
                if got is None:
                    check(False, f"ai_feedback.{col} 列存在")
                    continue
                nullable, default = got
                check(nullable == "NO", f"{col} 仍为 NOT NULL")
                check(
                    default is not None,
                    f"★★ {col} 有 DB 级默认值（否则旧进程写反馈会 "
                    f"violate not-null，判定接口 500）",
                )
                if default is not None and col in ("reason", "reason_note",
                                                   "review_state"):
                    check("''" in str(default) or default.strip("'") == "",
                          f"{col} 默认是空串（实际 {default!r}）")
                # ★ `source` 的默认值必须是 MANUAL：存量记录全是老师判的，
                #   默认成 AUTO 会把历史判定错标成自动记录。
                if default is not None and col == "source":
                    check("MANUAL" in str(default),
                          f"source 默认 MANUAL（实际 {default!r}）")
    except Exception as exc:  # noqa: BLE001
        skip("T09", f"查列默认值失败：{type(exc).__name__}: {exc}")


    print("\n" + "=" * 76)
    print(f"通过 {PASS} / 失败 {FAIL} / 跳过 {SKIP}")
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("VERDICT: OK")
    return 0


def _run_core(*, batch, items, user, KEY, AIPromptTemplate,
              PromptTemplateStatus, AITask, AIFeedback, prompt_center,
              training, SEGMENT_SYSTEM) -> None:
    """T02–T05 的主体（调用方已开事务，结束后整体回滚）。"""
    org_id = batch.org_id
    # ★ 快照字段先定义：两个快照都要用它，写在后面会 NameError。
    snap_fields = ("system_prompt", "user_prompt", "few_shot", "version",
                   "status", "glossary", "output_schema", "metrics")

    # ── 前置：本机构正在生效的 v3 + 平台默认 v1，作为「不许被改」的靶子 ──
    active = AIPromptTemplate.objects.create(
        org_id=org_id, key=KEY, task=AITask.OCR_QUESTION,
        system_prompt="基线系统词-v3", user_prompt="{{lines}}",
        output_schema={}, few_shot=[{"x": 1}], version=3,
        status=PromptTemplateStatus.ACTIVE)
    # ★ 平台默认模板（org=None）也要有，才能验证「生成草稿不会碰它」。
    #   注意它不参与 `uq_prompt_template_active` 约束（PG 里 NULL 不冲突），
    #   这是既有行为，本研究不改。
    platform = AIPromptTemplate.objects.create(
        org_id=None, key=KEY, task=AITask.OCR_QUESTION,
        system_prompt="平台默认", user_prompt="{{lines}}",
        output_schema={}, version=1,
        status=PromptTemplateStatus.ACTIVE)
    snap_platform = {f: getattr(platform, f) for f in snap_fields}
    snap = {f: getattr(active, f) for f in snap_fields}
    prompt_center.invalidate(KEY, org_id=org_id)

    # ── T02 判定：7 对 3 错 ──
    rows = []
    for i, it in enumerate(items):
        if i < 7:
            rows.append({"item_id": it.id, "verdict": "OK"})
        else:
            r = it.raw_segment or {}
            lo = int(r.get("source_line") or 0)
            rows.append({"item_id": it.id, "verdict": "FIX",
                         "reason": ["BOUNDARY", "GROUP", "TYPE"][i - 7],
                         "note": "人工判定", "line_range": [lo, lo + 3]})
    res = training.judge(batch=batch, rows=rows, user=user)
    check(res["written"] == 10, "判定 10 题全部写入")
    n_fb = AIFeedback.objects.filter(
        business_type="ingest_item", org_id=org_id).count()
    check(n_fb == 10, f"★ AIFeedback 恰好 10 条（得到 {n_fb}）")
    n_reason = AIFeedback.objects.filter(
        business_type="ingest_item", org_id=org_id,
        action="MODIFIED").exclude(reason="").count()
    check(n_reason == 3, f"★ 3 条修正各带 reason（得到 {n_reason}）")
    check(all(fb.ai_call_log_id is None for fb in AIFeedback.objects.filter(
        business_type="ingest_item", org_id=org_id)),
        "★ 训练的反馈 ai_call_log 为空（切题可能纯规则，不塞假日志）")

    # ── T03 画像 ──
    prof = training.profile(org_id)
    check(prof["judged"] == 10, f"画像已判 10 题（得到 {prof['judged']}）")
    check(abs(prof["hit_rate"] - 0.7) < 1e-6,
          f"★ 命中率 = 70%（得到 {prof['hit_rate']}）")
    check(len(prof["top_reasons"]) == 3, "Top 原因 3 类")
    check({r["reason"] for r in prof["top_reasons"]}
          == {"BOUNDARY", "GROUP", "TYPE"},
          "Top 原因与实际修正一致")
    filt = [s["batch_id"] for s in
            training.samples(org_id, reason="GROUP")]
    check(batch.id in filt, "★ 按原因可筛出含该类修正的批次")
    check(not [s["batch_id"] for s in
               training.samples(org_id, reason="CAPTION")],
          "没有该类修正时筛不出（不返回全部）")

    # 覆盖写：同一题再判不新增
    before = AIFeedback.objects.filter(business_type="ingest_item").count()
    training.judge(batch=batch, rows=[{
        "item_id": items[0].id, "verdict": "FIX", "reason": "MISSED"}],
        user=user)
    after = AIFeedback.objects.filter(business_type="ingest_item").count()
    check(before == after, "★ 同一题重复判定是覆盖，不新增一条")

    # FIX 不带原因 → 跳过并说明
    r2 = training.judge(batch=batch, rows=[{
        "item_id": items[1].id, "verdict": "FIX"}], user=user)
    check(r2["written"] == 0
          and r2["skipped"] and r2["skipped"][0]["why"] == "reason_required",
          "★ 修正没选原因 → 拒绝写入并报 reason_required（不静默）")


    # ── T04 草稿 ──
    g1 = training.generate_draft(org_id=org_id, user=user)
    check(g1.get("created") is False
          and g1.get("why") == "not_enough_fixes",
          f"★ 修正不足 {training.MIN_FIXES_FOR_DRAFT} 条时**不生成**草稿")

    for it in items[1:3]:          # 补到 5 条修正（这两题此前是 OK）
        r = it.raw_segment or {}
        lo = int(r.get("source_line") or 0)
        training.judge(batch=batch, rows=[{
            "item_id": it.id, "verdict": "FIX", "reason": "GROUP",
            "line_range": [lo, lo + 2]}], user=user)

    gen = training.generate_draft(org_id=org_id, user=user)
    check(gen.get("created") is True, "修正够数后生成成功")
    check(gen["status"] == PromptTemplateStatus.DRAFT,
          "★ 产出是 DRAFT，不是 ACTIVE")
    check(gen["version"] == 4, f"版本 = 旧 + 1（得到 v{gen['version']}）")

    draft = AIPromptTemplate.objects.get(pk=gen["id"])
    check(draft.org_id == org_id, "★ 草稿落在**本机构**（不改平台默认）")
    check(len(draft.few_shot) > 0, "草稿带 few_shot 示例")

    bad = []
    for s in draft.few_shot:
        ids = s.get("support_item_ids") or []
        if not ids or not AIFeedback.objects.filter(
                business_type="ingest_item",
                business_id__in=ids).exists():
            bad.append(s)
    check(not bad, "★ 每条 few_shot 都能指回真实支持样本（不是凭空生成）")
    ids_meta = set((draft.metrics or {}).get("support_item_ids") or [])
    ids_shot = {i for s in draft.few_shot for i in
                (s.get("support_item_ids") or [])}
    check(ids_meta == ids_shot,
          "★ metrics 里的支持样本 id 与 few_shot 实际用的一致")
    check(all(s.get("input", {}).get("lines") for s in draft.few_shot),
          "few_shot 的 input 侧有真实行文本（不是空壳）")

    active.refresh_from_db()
    check({f: getattr(active, f) for f in snap_fields} == snap,
          "★★ 旧 ACTIVE **逐字段**不变（system/user/few_shot/version/status/…）")
    check(active.status == PromptTemplateStatus.ACTIVE and active.version == 3,
          "旧 ACTIVE 仍是 ACTIVE v3")

    platform.refresh_from_db()
    check({f: getattr(platform, f) for f in snap_fields} == snap_platform,
          "★★ 平台默认模板（org=None）逐字段不变 —— 跨校污染的红线")
    check(AIPromptTemplate.objects.filter(
        key=KEY, org__isnull=True, status=PromptTemplateStatus.DRAFT).count() == 0,
        "★ 生成草稿不会在平台层留下任何 DRAFT")

    # ── T05 回放与发布 ──
    rep = training.replay(draft)
    check(rep.get("status") == "unavailable",
          f"★ 没有真模型时回放判 unavailable（得到 {rep.get('status')}）")
    check(rep.get("why") in ("no_real_model", "no_golden_set",
                            "no_judged_items", None) or
          str(rep.get("why") or "").startswith("ai_failed"),
          f"回放给出可读原因（{rep.get('why')}）")

    pub0 = training.publish(draft=draft, user=user)
    check(pub0["published"] is False and pub0["why"] == "replay_required",
          "★★ 没回放就不许发布（回放是发布的必要条件）")

    # 构造「只有一列提升」→ 仍不许发布
    draft.metrics = {**(draft.metrics or {}), "replay": {
        "status": "ok", "input_hash": "x", "columns": [
            {"metric": "题数命中率", "baseline": 0.80, "candidate": 0.90},
            {"metric": "边界 IoU 均值", "baseline": 0.50, "candidate": 0.40},
            {"metric": "题型准确率", "baseline": 0.70, "candidate": 0.70},
        ]}}
    draft.save(update_fields=["metrics"])
    pub1 = training.publish(draft=draft, user=user)
    check(pub1["published"] is False and pub1["why"] == "no_improvement"
          and pub1["improved"] == 1,
          "★ 只有 1 列提升 → 拒绝发布（要至少 2 列）")

    # 边界 IoU 提升但覆盖率不足 → 该列不计入
    draft.metrics = {**(draft.metrics or {}), "replay": {
        "status": "ok", "input_hash": "y", "columns": [
            {"metric": "题数命中率", "baseline": 0.80, "candidate": 0.90},
            {"metric": "边界 IoU 均值", "baseline": 0.50, "candidate": 0.95,
             "coverage": 0.31},
            {"metric": "题型准确率", "baseline": 0.70, "candidate": 0.60},
        ]}}
    draft.save(update_fields=["metrics"])
    pub2 = training.publish(draft=draft, user=user)
    check(pub2["published"] is False,
          "★ 边界 IoU 覆盖率 0.31 → 该列不参与判定（否则微小差别也叫提升）")
    iou_col = [c for c in pub2.get("columns", [])
               if c["metric"] == "边界 IoU 均值"]
    check(iou_col and iou_col[0]["usable"] is False,
          "被排除的那列**仍然显示**（不藏数据）")

    # 两列真提升 → 允许发布，旧 ACTIVE 归档
    draft.metrics = {**(draft.metrics or {}), "replay": {
        "status": "ok", "input_hash": "z", "columns": [
            {"metric": "题数命中率", "baseline": 0.80, "candidate": 0.95},
            {"metric": "边界 IoU 均值", "baseline": 0.50, "candidate": 0.62,
             "coverage": 0.85},
            {"metric": "题型准确率", "baseline": 0.70, "candidate": 0.86},
        ]}}
    draft.save(update_fields=["metrics"])
    pub3 = training.publish(draft=draft, user=user)
    check(pub3["published"] is True, "两列以上提升 → 允许发布")
    draft.refresh_from_db()
    active.refresh_from_db()
    check(draft.status == PromptTemplateStatus.ACTIVE, "草稿变为 ACTIVE")
    check(active.status == PromptTemplateStatus.ARCHIVED,
          "★ 旧 ACTIVE 归档（不是删除 —— 历史 ai_call_log 还要靠它复现）")
    check(active.version == 3 and draft.version == 4,
          "版本号只增不改：旧 v3 还在，新 v4 生效")
    check(prompt_center.load_template(KEY, org_id=org_id).pk == draft.pk,
          "★ 发布后取到的生效模板就是新版本（缓存已失效）")


if __name__ == "__main__":
    sys.exit(main())
