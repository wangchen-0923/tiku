"""验收：导入批次的**科目范围多选**（2026-11-15）。

    <py3.12> scripts/verify_ingest_multi_course.py

**这一轮改了什么**

  ① 上传页原来**没有科目选择器**，前端只能带 `courses[0]`；而
     `Course.Meta.ordering = ["sort_order", "id"]` 且两门课 sort_order 都是 0，
     于是**永远是机械基础**。
     实测批次 10033：《零件测量》的卷子被限定在机械基础 262 个节点里，
     27 题有 22 题拿不到知识点（`AI_NODE_BAD_PAYLOAD` 19 条、
     `LOW_CONFIDENCE` 3 条），只有 5 题写进了（而且挂的是机械基础）。
  ② 候选原来是 `order_by("id")[:200]`。全校 465 个绑任务的节点里按 id 取前
     200 条，实测一门课占 159 条、另一门只剩 41 条 —— 「不选科目 = 全部科目」
     在行为上等于「几乎只覆盖一门课」。改成按科目分桶、每桶 `ceil(200/n)` 条。
  ③ 模型返回 `node_id=0`（系统提示明确要求「没有匹配就返回 0」）被误判成
     `AI_NODE_BAD_PAYLOAD`，界面显示红字「AI 返回格式异常」，
     而真相是「这个科目的候选里没有这道题的知识点」。

**判据**

  M01 多科目候选：`course_ids=[c1, c2]` → 候选**同时**含两门课的节点
  M02 空范围 = 全部科目：候选覆盖自建的每一门课（不只是 id 小的那门）
  M03 单科目仍然只含那一门（回归：别把「均衡」写成「不分课程」）
  M04 `node_id=0` → `AI_NODE_NO_MATCH`，不是 `AI_NODE_BAD_PAYLOAD`
  M05 上传入参接受 `course_ids` 列表并原样返回
  M06 `course_ids` 跨机构被拒（不静默剔除）
  M07 `course_id` 与 `course_ids` 矛盾被拒（不猜哪个对）
  M08 存量兜底：只有 `course` 的批次，`scope_course_ids == [course.id]`
  M08c `course_ids` 的 DB 默认值是 JSON **数组**（写成字符串 `"[]"` 会让整页 500）
  M08d 存量批次的 `course_ids` 全是数组（无字符串残留）
  M09 落库归一：`course_ids` 有值、单门才写 `course`（源码级，防回退）
  M10 前端上传卡片是**多选**，且明说「不选 = 全部科目」
  M11 前端不再默认选第一门课（`courses.value[0].id` 已删）
  M12 校对页的科目下拉**可改且回写批次**（`onScopeChange` → `PATCH batches/{id}/`）
  M12b 改不了时（切题中 / 已完成）下拉禁用**并写出原因**，不靠 400 教老师
  M13 范围外的 `node_id` 提交被后端拒绝（防绕过界面直接 PATCH）
  M14 收回范围导致知识点越界 → **拒绝**并列出题号，库里范围不变
  M15 授权 `clear_out_of_scope` 后才清空越界知识点，且逐题留痕 `scope_reset`
  M16 单门写 `course`、多门写 NULL（单值列不许撒谎）
  M17 跨机构 / 不存在的课被拒（不静默剔除）
  M18 切题中 / 已完成拒绝改范围（解析线程已把范围读进内存）
  M19 视图 PATCH 走 `set_batch_scope`，审计动作 `ingest.batch_scope` 已登记

★ 所有写操作都在 `transaction.atomic()` + `set_rollback(True)` 里做：
  自建的课/章/任务/知识点/批次**一定回滚**。
★ 不调真模型：`ai_assist._call` 全程被替换（`_CallSpy`）。
"""

from __future__ import annotations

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

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.db import connection, transaction  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.ingest import ai_assist  # noqa: E402
from apps.ingest.models import IngestBatch  # noqa: E402
from apps.ingest.serializers import IngestUploadSerializer  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Chapter, Course, KnowledgeNode, Task,
)

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class _CallSpy:
    """替掉 `ai_assist._call`：只抓 payload，不调模型。

    ★ `provider` 不能是 `"echo"` —— 那会被 `_is_echo` 判成「没配真模型」，
      于是 M01–M03 全部走 `AI_NODE_UNAVAILABLE`，看起来像「候选构造坏了」。
    """

    def __init__(self, reply: dict | None = None) -> None:
        self.calls: list[dict] = []
        self.reply = reply

    def __call__(self, **kwargs):  # noqa: ANN003
        self.calls.append(kwargs)
        if self.reply is not None:
            return self.reply
        return {"ok": False, "status": "STUB", "error": "spy",
                "provider": "stub", "prompt_source": "test",
                "prompt_version": None, "prompt_fallback": False,
                "call_log_id": None}

    def node_ids(self) -> list[int]:
        """最后一次调用里发给模型的候选 node_id 列表。"""
        if not self.calls:
            return []
        return [n["node_id"] for n in
                (self.calls[-1]["payload"].get("nodes") or [])]


def _make_course(org_id: int, tag: str, node_code: str):
    """在**当前事务**里自建 课 + 章 + 任务 + 知识点。调用方负责回滚。"""
    c = Course.objects.create(org_id=org_id, name=f"验收课{tag}", code=f"MC{tag}")
    ch = Chapter.objects.create(
        org_id=org_id, course=c, subject="验收", seq=1, name=f"章{tag}")
    tk = Task.objects.create(
        org_id=org_id, course=c, chapter=ch, seq=1,
        name=f"任务{tag}", code=f"MC{tag}-T1")
    n = KnowledgeNode.objects.create(
        org_id=org_id, course=c, task=tk, subject="验收",
        name=f"知识点{tag}", code=node_code)
    return c, n


def part_candidate() -> None:
    """M01–M04：候选范围与「无匹配」语义。"""
    org_id = IngestBatch.objects.values_list("org_id", flat=True).first()
    if org_id is None:
        for k in ("M01", "M02", "M03", "M04"):
            check(k, False, "库里没有批次，取不到机构")
        return

    real = ai_assist._call
    try:
        with transaction.atomic():
            ca, na = _make_course(org_id, "A", "MC-A-K1")
            cb, nb = _make_course(org_id, "B", "MC-B-K1")
            item = {"stem_text": "测试题干", "qtype": "SINGLE_CHOICE"}

            # ── M01 多科目 ──
            spy = _CallSpy()
            ai_assist._call = spy  # type: ignore[assignment]
            ai_assist._suggest_node(
                org_id=org_id, teacher_id=None, item=item,
                course_ids=[ca.id, cb.id])
            ids = spy.node_ids()
            check("M01 多科目候选同时含两门课的节点",
                  na.id in ids and nb.id in ids,
                  f"候选 {len(ids)} 个 · 含A={na.id in ids} 含B={nb.id in ids}")

            # ── M02 空范围 = 全部科目 ──
            spy2 = _CallSpy()
            ai_assist._call = spy2  # type: ignore[assignment]
            ai_assist._suggest_node(
                org_id=org_id, teacher_id=None, item=item, course_ids=[])
            ids_all = spy2.node_ids()
            check("M02 空范围时候选覆盖全部科目（自建两门都在）",
                  na.id in ids_all and nb.id in ids_all,
                  f"候选 {len(ids_all)} 个 · 含A={na.id in ids_all} "
                  f"含B={nb.id in ids_all}")

            # ── M03 单科目仍然只含那一门 ──
            spy3 = _CallSpy()
            ai_assist._call = spy3  # type: ignore[assignment]
            ai_assist._suggest_node(
                org_id=org_id, teacher_id=None, item=item, course_ids=[ca.id])
            ids_one = spy3.node_ids()
            check("M03 单科目只含那一门的节点",
                  na.id in ids_one and nb.id not in ids_one,
                  f"候选 {ids_one[:5]}…")

            # ── M04 node_id=0 是「无匹配」，不是「格式错」──
            spy4 = _CallSpy(reply={
                "ok": True, "provider": "stub",
                "data": {"node_id": 0, "confidence": 0.95,
                         "reason": "候选里没有匹配项"},
            })
            ai_assist._call = spy4  # type: ignore[assignment]
            ok, code, detail = ai_assist._suggest_node(
                org_id=org_id, teacher_id=None, item=item,
                course_ids=[ca.id, cb.id])
            check("M04 node_id=0 → AI_NODE_NO_MATCH（不是 BAD_PAYLOAD）",
                  (not ok) and code == "AI_NODE_NO_MATCH",
                  f"{code} · {detail[:70]}")
            transaction.set_rollback(True)
    finally:
        ai_assist._call = real  # type: ignore[assignment]


def part_upload() -> None:
    """M05–M07：上传入参。"""
    org_id = IngestBatch.objects.values_list("org_id", flat=True).first()
    if org_id is None:
        for k in ("M05", "M06", "M07"):
            check(k, False, "库里没有批次，取不到机构")
        return

    with transaction.atomic():
        ca, _na = _make_course(org_id, "U1", "MC-U1-K1")
        cb, _nb = _make_course(org_id, "U2", "MC-U2-K1")

        # ★ 必须用 `SimpleUploadedFile`：`io.BytesIO` 不被 DRF 的 FileField
        #   认成文件（报「提交的数据不是一个文件」），于是 `is_valid()`
        #   因为 file 而不是因为 course_ids 变红 —— 被测对象被噪声顶掉了。
        f = SimpleUploadedFile("a.docx", b"x")
        s = IngestUploadSerializer(
            data={"file": f, "course_ids": [ca.id, cb.id]},
            context={"org_id": org_id})
        valid = s.is_valid()
        check("M05 上传接受 course_ids 列表并原样返回",
              valid and s.validated_data.get("course_ids") == [ca.id, cb.id],
              f"valid={valid} err={s.errors}")

        # ── M06 跨机构 ──
        other = Course.objects.create(
            org_id=org_id + 999, name="外机构课MC", code="MC-OTHER")
        f2 = SimpleUploadedFile("a.docx", b"x")
        s2 = IngestUploadSerializer(
            data={"file": f2, "course_ids": [ca.id, other.id]},
            context={"org_id": org_id})
        ok2 = not s2.is_valid()
        check("M06 course_ids 含外机构课程 → 拒绝（不静默剔除）",
              ok2 and "course_ids" in (s2.errors or {}),
              f"errors={dict(s2.errors or {})}")

        # ── M07 单值与多选矛盾 ──
        f3 = SimpleUploadedFile("a.docx", b"x")
        s3 = IngestUploadSerializer(
            data={"file": f3, "course_id": ca.id, "course_ids": [cb.id]},
            context={"org_id": org_id})
        ok3 = not s3.is_valid()
        check("M07 course_id 不在 course_ids 里 → 拒绝（不猜哪个对）",
              ok3 and "course_id" in (s3.errors or {}),
              f"errors={dict(s3.errors or {})}")
        transaction.set_rollback(True)


def part_update_guard() -> None:
    """M13：范围外的 `node_id` 提交必须被拒（防线在服务端，不靠界面）。"""
    from apps.common.exceptions import ZfError
    from apps.ingest import pipeline
    from apps.ingest.models import IngestItem

    org_id = IngestBatch.objects.values_list("org_id", flat=True).first()
    teacher = (User._base_manager.filter(org_id=org_id).order_by("id").first()
               if org_id else None)
    if org_id is None or teacher is None:
        check("M13 范围外 node 被拒", False, "找不到机构/账号")
        return

    with transaction.atomic():
        ca, na = _make_course(org_id, "G1", "MC-G1-K1")
        _cb, nb = _make_course(org_id, "G2", "MC-G2-K1")
        b = IngestBatch.objects.create(
            org_id=org_id, created_by=teacher, source_type="XLSX",
            status="REVIEWING", purpose="BANK", course_ids=[ca.id],
            file_keys=[])
        it = IngestItem.objects.create(
            org_id=org_id, batch=b, seq=1,
            raw_segment={"kind": "single", "qtype": "SINGLE_CHOICE",
                         "stem_text": "范围校验用", "options": []},
            source_ref={"page": 1})

        pipeline.update_item(org_id=org_id, user=teacher, item_id=it.id,
                             patch={"node_id": na.id})
        it.refresh_from_db()
        in_ok = (it.raw_segment or {}).get("node_id") == na.id

        rejected = False
        try:
            pipeline.update_item(org_id=org_id, user=teacher, item_id=it.id,
                                 patch={"node_id": nb.id})
        except ZfError:
            rejected = True
        it.refresh_from_db()
        check("M13 范围内 node 放行、范围外 node 被拒（不静默写入）",
              in_ok and rejected
              and (it.raw_segment or {}).get("node_id") == na.id,
              f"范围内写入={in_ok} 范围外被拒={rejected} "
              f"现值={(it.raw_segment or {}).get('node_id')}")
        transaction.set_rollback(True)


def part_model_and_source() -> None:
    """M08–M12：存量兜底、落库归一、前端契约。"""
    org_id = IngestBatch.objects.values_list("org_id", flat=True).first()
    teacher = User._base_manager.filter(org_id=org_id).order_by("id").first() \
        if org_id else None
    if org_id is None or teacher is None:
        check("M08 存量批次兜底", False, "找不到机构/账号")
    else:
        with transaction.atomic():
            ca, _ = _make_course(org_id, "L1", "MC-L1-K1")
            # ★ 只写 course（第七轮形态），不写 course_ids —— 这正是存量批次的样子
            b = IngestBatch.objects.create(
                org_id=org_id, created_by=teacher, source_type="XLSX",
                status="UPLOADED", purpose="BANK", course_id=ca.id,
                file_keys=[])
            check("M08 只有 course 的批次：scope_course_ids 兜底成 [course.id]",
                  b.scope_course_ids == [ca.id],
                  f"{b.scope_course_ids} · 期望 {[ca.id]}")

            b2 = IngestBatch.objects.create(
                org_id=org_id, created_by=teacher, source_type="XLSX",
                status="UPLOADED", purpose="BANK", course_id=None,
                course_ids=[], file_keys=[])
            check("M08b 没选科目的批次：scope_course_ids == []（= 全部科目）",
                  b2.scope_course_ids == [],
                  f"{b2.scope_course_ids}")
            transaction.set_rollback(True)

    # ── M08c / M08d：`db_default` 写错成字符串会让整页 500 ──
    # ★★ 这不是"理论风险"：0010 初版写的是 `Value("[]")`，DDL 生成
    #   `DEFAULT '"[]"'::jsonb`（JSON **字符串**）。读出来 `for x in "[]"`
    #   得到 `'['`，`int('[')` 抛 ValueError，批次详情直接 500（实测 4 条
    #   存量批次全中）。所以必须同时看 DDL 与存量形态，只看代码看不出来。
    with connection.cursor() as cur:
        cur.execute(
            "SELECT column_default FROM information_schema.columns "
            "WHERE table_name='ingest_batch' AND column_name='course_ids'")
        row = cur.fetchone()
        default = (row[0] if row else "") or ""
        cur.execute(
            "SELECT count(*) FROM ingest_batch "
            "WHERE jsonb_typeof(course_ids) <> 'array'")
        bad_rows = cur.fetchone()[0]
    check("M08c 列默认值是 JSON 数组（不是字符串 \"[]\"）",
          "[]" in default and '"[]"' not in default,
          f"default={default}")
    check("M08d 存量批次的 course_ids 全是数组（无字符串残留）",
          bad_rows == 0, f"异常 {bad_rows} 行")

    src = read("server/apps/ingest/pipeline.py")
    check("M09 落库归一：写 course_ids，单门才写 course",
          "course_ids=course_scope" in src
          and "single_course_id = course_scope[0] if len(course_scope) == 1"
          in src,
          "pipeline.start_batch_async 里有归一逻辑")

    imp = read("web/src/views/ImportView.vue")
    check("M10 上传卡片科目是多选，且写明「不选 = 全部科目」",
          'v-model="uploadCourseIds" multiple' in imp
          and "不选 = 全部科目" in imp,
          "有多选控件")
    check("M11 不再默认选第一门课（赋值语句已删）",
          "= courses.value[0].id" not in imp,
          "没有「列表第一门」这个默认值")
    # ★ 2026-11-16 契约变更：「只读标签」是本轮之前的**临时补救**（当时那个
    #   下拉只改前端变量、不回写批次）。现在有了 `PATCH batches/{id}/`，
    #   判据反过来：下拉必须在、必须绑到 `onScopeChange`，且那个函数
    #   **真的调后端** —— 只改本地变量的「假控件」不许回来。
    check("M12 校对页科目可改，且改的是**批次**（不是只改前端变量）",
          'v-model="scopeCourseIds" multiple' in imp
          and '@change="onScopeChange"' in imp
          and "I.updateBatchScope(" in imp
          # ★ 判据要盯**模板用法**，不能盯类名字面量：删样式时留了一句
          #   「`.imp__scopetags` 已删除」的注释，`"imp__scopetags" not in imp`
          #   会被这句注释判红 —— 判据命中注释是这一类断言最常见的假阳性。
          and 'class="imp__scopetags"' not in imp,
          "多选下拉 → onScopeChange → PATCH batches/{id}/")
    # ★ M12b：控件必须**提前**把「改不了」说出来，而不是让老师点了收 400。
    #   这两条与 `pipeline.set_batch_scope` 的拒绝条件逐条对应 —— 前端提示
    #   与后端判据分叉的后果是「界面说能改、后端说不行」，或反过来。
    check("M12b 改不了时下拉禁用**并说明原因**（不靠 400 教老师）",
          ":disabled=\"scopeSaving || !scopeEditable\"" in imp
          and "scopeLockReason" in imp
          and "'COMPLETED'" in imp and "'PARSING'" in imp,
          "scopeEditable / scopeLockReason 与后端拒绝条件对齐")


def part_scope_change() -> None:
    """M14–M19：改批次科目范围（校对页可改，2026-11-16）。"""
    print("\n【M14–M19 · 校对页改科目范围】")
    from apps.common.exceptions import ZfError
    from apps.ingest import pipeline
    from apps.ingest.models import IngestBatchStatus, IngestItem
    from apps.ingest.serializers import IngestBatchScopeSerializer

    org_id = IngestBatch.objects.values_list("org_id", flat=True).first()
    teacher = (User._base_manager.filter(org_id=org_id).order_by("id").first()
               if org_id else None)
    if org_id is None or teacher is None:
        for n in ("M14", "M15", "M16", "M17", "M18", "M19"):
            check(f"{n} 改科目范围", False, "找不到机构/账号")
        return

    with transaction.atomic():
        ca, na = _make_course(org_id, "P1", "MC-P1-K1")
        cb, nb = _make_course(org_id, "P2", "MC-P2-K1")
        b = IngestBatch.objects.create(
            org_id=org_id, created_by=teacher, source_type="XLSX",
            status=IngestBatchStatus.REVIEWING, purpose="BANK",
            course_id=None, course_ids=[ca.id, cb.id], file_keys=[],
        )
        i1 = IngestItem.objects.create(
            org=ca.org, batch=b, seq=1, raw_segment={"node_id": na.id})
        i2 = IngestItem.objects.create(
            org=ca.org, batch=b, seq=2, raw_segment={"node_id": nb.id})

        # ── M14 收回范围：越界 → 拒绝，且**一个字都不改** ──
        err = None
        try:
            pipeline.set_batch_scope(
                org_id=org_id, user=teacher, batch_id=b.id,
                course_ids=[ca.id])
        except ZfError as exc:
            err = exc
        b.refresh_from_db()
        oos = (err.extra.get("out_of_scope") if err else None) or []
        check("M14 越界知识点默认拒绝（400 + 列出题号），库里范围不变",
              err is not None
              and err.zf_code == "COMMON.VALIDATION_ERROR"
              and [x["seq"] for x in oos] == [2]
              and b.scope_course_ids == [ca.id, cb.id],
              f"seq={[x['seq'] for x in oos]} · 范围={b.scope_course_ids}")

        # ── M15 授权后清空：范围改了、越界题的知识点被清、留痕 ──
        res = pipeline.set_batch_scope(
            org_id=org_id, user=teacher, batch_id=b.id,
            course_ids=[ca.id], clear_out_of_scope=True)
        b.refresh_from_db()
        i1.refresh_from_db()
        i2.refresh_from_db()
        raw2 = i2.raw_segment or {}
        check("M15 授权后：范围改成 [A]、B 门那道题的 node_id 被清空并留痕",
              b.scope_course_ids == [ca.id]
              and raw2.get("node_id") is None
              and (raw2.get("scope_reset") or {}).get("node_id") == nb.id
              and i1.raw_segment.get("node_id") == na.id
              and [x["item_id"] for x in res["cleared"]] == [i2.id],
              f"cleared={res['cleared']} · reset={raw2.get('scope_reset')}")

        # ── M16 单门写 `course`、多门写 None（单值列不许撒谎） ──
        pipeline.set_batch_scope(
            org_id=org_id, user=teacher, batch_id=b.id, course_ids=[ca.id])
        b.refresh_from_db()
        single_ok = b.course_id == ca.id
        pipeline.set_batch_scope(
            org_id=org_id, user=teacher, batch_id=b.id,
            course_ids=[ca.id, cb.id])
        b.refresh_from_db()
        check("M16 单门时写 `course`，多门时 `course` 必须是 NULL",
              single_ok and b.course_id is None
              and b.scope_course_ids == [ca.id, cb.id],
              f"course={b.course_id} scope={b.scope_course_ids}")

        # ── M17 跨机构课 / 不存在的课：序列化器拒绝（不静默剔除） ──
        # ★ 与 M06 同法造外机构课：`org_id + 999` 这个机构在库里存在
        #   （M06 就是这么造的）。用「找一个别的机构的存量课」会随数据漂移 ——
        #   库里某天没有跨机构数据，这条判据就会退化成 `course_ids:[0]`
        #   撞 min_value，看着是绿的，其实什么都没验。
        other = Course.objects.create(
            org_id=org_id + 999, name="外机构课SC", code="MC-SC-OTHER")
        s_x = IngestBatchScopeSerializer(
            data={"course_ids": [ca.id, other.id]}, context={"org_id": org_id})
        s_n = IngestBatchScopeSerializer(
            data={"course_ids": [ca.id, 98765432]}, context={"org_id": org_id})
        # ★ 必须先 `is_valid()` 再读 `.errors`（DRF 抛 AssertionError，
        #   而不是返回空字典）—— 这一条会把「没跑校验」伪装成「没有错误」。
        ok_x = not s_x.is_valid()
        ok_n = not s_n.is_valid()
        msg_x = str(s_x.errors)
        msg_n = str(s_n.errors)
        check("M17 跨机构 / 不存在的课被拒（不静默剔除）",
              ok_x and "不属于当前机构" in msg_x
              and ok_n and "不存在" in msg_n,
              f"跨机构={msg_x} 不存在={msg_n}")

        # ── M18 切题中 / 已完成：拒绝（解析线程已把范围读进内存） ──
        b.status = IngestBatchStatus.PARSING
        b.save(update_fields=["status"])
        e1 = None
        try:
            pipeline.set_batch_scope(
                org_id=org_id, user=teacher, batch_id=b.id, course_ids=[])
        except ZfError as exc:
            e1 = exc
        b.status = IngestBatchStatus.COMPLETED
        b.save(update_fields=["status"])
        e2 = None
        try:
            pipeline.set_batch_scope(
                org_id=org_id, user=teacher, batch_id=b.id, course_ids=[])
        except ZfError as exc:
            e2 = exc
        check("M18 切题中 / 已完成都拒绝改范围（不制造「界面与 AI 范围不一致」）",
              e1 is not None and "正在切题" in str(e1.detail)
              and e2 is not None and "已完成" in str(e2.detail),
              f"{getattr(e1, 'detail', None)} / {getattr(e2, 'detail', None)}")
        # ★ 回滚标记必须放在**块的最后**：`set_rollback(True)` 之后连接进入
        #   「本事务已脏」状态，再执行任何查询都会 `TransactionManagementError`
        #   （我第一次把它写在块首，脚本连自建的课都插不进去）。
        transaction.set_rollback(True)

    # ── M19 接线：视图 PATCH → pipeline、审计动作已登记 ──
    views = read("server/apps/ingest/views.py")
    audit = read("server/apps/audit/models.py")
    check("M19 批次详情有 PATCH 且走 set_batch_scope；审计动作已登记",
          "def patch(self, request: Request, pk: int)" in views
          and "pipeline.set_batch_scope(" in views
          and "INGEST_BATCH_SCOPE" in audit,
          "PATCH batches/{id}/ + ingest.batch_scope")

    # ── M20 真接口：路由真的注册了，且错误体的 `out_of_scope` 到得了前端 ──
    # ★ 源码级判据证明不了「路由注册了没有」—— 写错 `urls.py` 时源码检查全绿、
    #   请求 404。而且前端 `ApiError.extra('out_of_scope')` 依赖的是
    #   **错误响应里的 `data`**，这一层拼装也必须真跑一次。
    from rest_framework.test import APIClient

    admin = (User.objects.filter(username="admin").first()
             or User.objects.filter(is_active=True).first())
    if admin is None:
        check("M20 真接口 PATCH 走通", False, "库里没有可用用户")
        return
    client = APIClient()
    client.force_authenticate(user=admin)
    org2 = admin.org_id or org_id
    with transaction.atomic():
        cx, nx = _make_course(org2, "Q1", "MC-Q1-K1")
        cy, ny = _make_course(org2, "Q2", "MC-Q2-K1")
        bq = IngestBatch.objects.create(
            org_id=org2, created_by=admin, source_type="XLSX",
            status=IngestBatchStatus.REVIEWING, purpose="BANK",
            course_ids=[cx.id, cy.id], file_keys=[])
        iq = IngestItem.objects.create(
            org=admin.org, batch=bq, seq=1, raw_segment={"node_id": ny.id})

        r1 = client.patch(f"/api/v1/ingest/batches/{bq.id}/",
                          {"course_ids": [cx.id]}, format="json")
        body1 = r1.json() if r1.status_code < 500 else {}
        oos = (body1.get("data") or {}).get("out_of_scope") or []
        bq.refresh_from_db()
        check("M20a 真接口：越界默认 400，错误体带 out_of_scope（前端靠它弹确认）",
              r1.status_code == 400 and [x["seq"] for x in oos] == [1]
              and bq.scope_course_ids == [cx.id, cy.id],
              f"status={r1.status_code} oos={[x['seq'] for x in oos]}")

        r2 = client.patch(f"/api/v1/ingest/batches/{bq.id}/",
                          {"course_ids": [cx.id], "clear_out_of_scope": True},
                          format="json")
        body2 = r2.json() if r2.status_code < 500 else {}
        bq.refresh_from_db()
        iq.refresh_from_db()
        d2 = body2.get("data") or {}
        check("M20b 真接口：授权后 200、范围改库、知识点清空、回执带 cleared",
              r2.status_code == 200 and bq.scope_course_ids == [cx.id]
              and (iq.raw_segment or {}).get("node_id") is None
              and [x["item_id"] for x in (d2.get("cleared") or [])] == [iq.id]
              and d2.get("ai_rerun") is False,
              f"status={r2.status_code} cleared={d2.get('cleared')}")

        r3 = client.patch(f"/api/v1/ingest/batches/{bq.id}/",
                          {"course_ids": [cx.id, 98765432]}, format="json")
        check("M20c 真接口：不存在的课 → 400（不是 500，也不是静默通过）",
              r3.status_code == 400,
              f"status={r3.status_code}")
        transaction.set_rollback(True)


def main() -> int:
    print("=" * 64)
    print("导入科目多选验收 · 候选范围 / 无匹配语义 / 上传入参 / 前端契约")
    print("=" * 64)
    part_candidate()
    print("-" * 64)
    part_upload()
    print("-" * 64)
    part_update_guard()
    print("-" * 64)
    part_model_and_source()
    print("-" * 64)
    part_scope_change()
    print("=" * 64)
    ok = sum(1 for _n, o, _d in _results if o)
    bad = len(_results) - ok
    print(f"PASS {ok} / FAIL {bad}")
    for n, o, d in _results:
        if not o:
            print(f"  ✗ {n}  → {d}")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
