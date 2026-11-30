"""验收：导入校对页的知识点范围（V-97）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_DB_PASSWORD=zhifou ZF_DB_ENGINE=pg ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_node_scope.py

★★ 修的是什么：
   前端 `loadOptions()` 里写着 `KM.listKpNodes(1)` —— 知识点下拉永远只装
   课程 1 的点。别的课的老师打开导入页，知识点一栏是空的，而界面不报错。

★★ 顺带修掉一条同族的「静默失效」：
   `update_item()` 原来对 `patch[k] is None` 一律当「没传」。于是前端
   「切课程 → 清空不属于新课的知识点」这个动作，界面看着清空了、提示也弹了，
   **库里还是旧 node_id** —— 一刷新就变回来，确认后题目挂到别的课的知识点上。

判据：
  N01 前端不再硬编码课程 id，且按科目**逐门**取知识点再合并
  N02 科目在**上传时多选**（不选 = 全部科目）；校对页可改，且**真的回写批次**
      （`PATCH batches/{id}/`；2026-11-16 起，见 `verify_ingest_multi_course` M14–M19）
  N03 范围定在导入时；范围外的 node_id 提交会被后端拒绝
  N04 候选为空时给的是「去知识库建」的空状态，不是一个空下拉
  N05 `node_id` 传 null 真的能清空（真接口，事务回滚）
  N06 `difficulty` 传 null 也能清空，且来源标记一并清掉
  N07 其余字段传 null 仍按「没传」处理（不许顺手把题干清空）
  N08 按课程取知识点的接口真的按 course 过滤（自建 + 回滚，不动活库）

★ 2026-11-15 起科目是**多选**（`course_ids`）。N01–N03 的判据随之改写：
  原 N03 护的是「切课时清空越界 node_id」，但校对页那个可切课的下拉
  从来就不回写批次（换了又变回去），所以防线改成「提交时拒绝」——
  它比事后清理更硬：清理会把老师已选好的题改成空值。
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.ingest.models import IngestBatch, IngestItem  # noqa: E402
from apps.ingest.pipeline import update_item  # noqa: E402
from apps.knowledge.models import Course, KnowledgeNode  # noqa: E402

VIEW = ROOT / "web" / "src" / "views" / "ImportView.vue"

PASSED = 0
FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def strip_comments(s: str) -> str:
    """去掉 JS/TS 注释。

    ★ 必须去：本文件里刻意留着「原来写死 `listKpNodes(1)`」的说明，
      不剥注释就会把**解释历史的那句话**当成现行代码判红。
    """
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    s = re.sub(r"//[^\n]*", "", s)
    return s


def main() -> int:
    src = VIEW.read_text(encoding="utf-8")
    code = strip_comments(src)

    print("\n【N01 · 前端不再硬编码课程 id】")
    check("没有 `listKpNodes(1)`",
          not re.search(r"listKpNodes\(\s*1\s*\)", code),
          "还在写死课程 1")
    # ★ 2026-11-15 改判据：科目从**单值**变成**多选**，`listKpNodes(courseId.value)`
    #   这种写法已经不存在了。意图没变 —— 「知识点必须按科目取，不是一次拉全校」，
    #   所以判据改成认新的取法：逐门课调接口再合并。
    check("loadOptions 逐门科目取知识点（不是一次拉全校）",
          bool(re.search(r"KM\.listKpNodes\(id\)", code))
          and "Promise.all" in code,
          "按科目循环取")
    # ★ 原判据钉的是字面 `onMounted(loadCourses)`。E3 之后挂载回调里还要
    #   拉「未完成的导入」，于是写成了块形式 `onMounted(() => { … })`。
    #   意图没变（挂载时必须真的去取课程列表），所以判据改成认两种写法 ——
    #   但**没有放宽**：仍然必须出现 `listCourses()` 且必须在 onMounted 里调。
    check("课程列表来自接口，不是常量数组",
          "listCourses()" in code
          and bool(re.search(
              r"onMounted\(\s*loadCourses\s*\)"           # 直接传函数引用
              r"|onMounted\([\s\S]{0,220}?loadCourses\(\)",  # 块里真调用
              code)),
          "没有在 onMounted 里取课程列表")

    print("\n【N02 · 三级：课程 → 章节/任务 → 知识点】")
    check("知识点下拉按组渲染（el-option-group）",
          "el-option-group" in code and "nodeGroups" in code)
    # ★ 2026-11-15：校对页的可切课下拉已删除（它从来就不回写批次，
    #   换了科目重开批次又变回去 —— 那是「看着能改、其实没改」）。
    # ★★ 2026-11-16 再改：批次科目范围现在**可以**在校对页改，但改法变了 ——
    #   走 `PATCH batches/{id}/` 真的落库，且收回范围时越界题要显式授权才清空。
    #   所以判据从「只读标签」改为「可改 + 真的回写」，两者不能同时成立。
    check("科目在上传时多选（不选 = 全部科目）",
          'v-model="uploadCourseIds" multiple' in code
          and "不选 = 全部科目" in code)
    check("校对页科目可改，且改的是批次（不是只改前端变量）",
          'v-model="scopeCourseIds" multiple' in code
          and '@change="onScopeChange"' in code
          and "I.updateBatchScope(" in code
          and 'class="imp__scopetags"' not in code)
    check("分组标签由章节名与任务名拼成",
          "chapter_name" in code and "task_name" in code)

    # ★★ 2026-11-15 改判据：原来这三条护的是「切课时清空越界 node_id」。
    #   现在科目范围在导入时定、校对页不可改，**界面上已经产生不出越界**，
    #   所以防线前移到「提交时拒绝」—— 比事后清理更硬：清理会把老师已经选好
    #   的题改成空值，而拒绝不会悄悄改数据。
    print("\n【N03 · 科目范围定在导入时；越界 node 提交被拒】")
    check("校对页按**库里的**范围取候选（不信前端缓存）",
          "Array.isArray(b.course_ids)" in code
          and "scopeCourseIds.value" in code)
    check("打开批次时按新范围重拉知识点",
          re.search(r"scopeCourseIds\.value\s*=\s*Array\.isArray\(b\.course_ids\)",
                    code) is not None
          and "void loadOptions()" in code)
    check("后端拒绝范围外的 node_id（防绕过界面直接 PATCH）",
          "不属于本批次的科目范围"
          in (ROOT / "server/apps/ingest/pipeline.py").read_text(encoding="utf-8"))

    print("\n【N04 · 候选为空给空状态而不是空下拉】")
    check("有 `#empty` 插槽",
          "#empty" in code)
    check("文案指向下一步（先去知识库建）",
          "先去「知识库」建" in code)

    print("\n【N05-N07 · 后端允许显式清空 node_id / difficulty】")
    admin = (User.objects.filter(username="admin").first()
             or User.objects.filter(is_active=True).first())
    if admin is None:
        check("有可用的验收账号", False, "库里没有可用用户，无法跑接口用例")
        print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
        return 1

    client = APIClient()
    client.force_authenticate(user=admin)

    try:
        with transaction.atomic():
            batch = IngestBatch.objects.create(
                org_id=admin.org_id or 1, created_by=admin, source_type="PDF",
            )
            item = IngestItem.objects.create(
                org_id=batch.org_id, batch=batch, seq=9001,
                raw_segment={
                    "kind": "single", "qtype": "SINGLE_CHOICE",
                    "stem_text": "验收临时题（事务回滚，不会留下）",
                    "options": [], "answer": None,
                    "node_id": 123456, "difficulty": 4,
                    "difficulty_source": "DEFAULT",
                },
            )

            ret = update_item(org_id=batch.org_id, user=admin,
                              item_id=item.id, patch={"node_id": None})
            item.refresh_from_db()
            check("N05 `node_id: null` 真的清空",
                  item.raw_segment.get("node_id") is None,
                  str(item.raw_segment.get("node_id")))

            ret = update_item(org_id=batch.org_id, user=admin,
                              item_id=item.id, patch={"difficulty": None})
            item.refresh_from_db()
            check("N06 `difficulty: null` 真的清空",
                  item.raw_segment.get("difficulty") is None,
                  str(item.raw_segment.get("difficulty")))
            check("N06 难度清空后不留下 `difficulty_source`",
                  not item.raw_segment.get("difficulty_source"),
                  str(item.raw_segment.get("difficulty_source")))

            before = item.raw_segment.get("stem_text")
            ret = update_item(org_id=batch.org_id, user=admin,
                              item_id=item.id, patch={"stem_text": None})
            item.refresh_from_db()
            check("N07 `stem_text: null` 仍按「没传」处理（不许被清空）",
                  item.raw_segment.get("stem_text") == before,
                  f"清空前={before!r} 清空后={item.raw_segment.get('stem_text')!r}")

            # 老师手改难度 → 来源变 MANUAL（与 V-95 配套）
            update_item(org_id=batch.org_id, user=admin,
                        item_id=item.id, patch={"difficulty": 2})
            item.refresh_from_db()
            check("N07 手改难度后来源变 MANUAL",
                  item.raw_segment.get("difficulty_source") == "MANUAL",
                  str(item.raw_segment.get("difficulty_source")))

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        check("接口用例未抛异常", False, f"{type(exc).__name__}: {exc}")

    print("\n【N08 · 换一门课，接口真的返回另一批知识点】")
    # ★★ 这一段原来是「在活库里找两门都有知识点的课，比集合不重合」。
    #   那个写法有两个毛病：① 依赖活库有第二门课（2026-10-31 我为了跑通它
    #   在库里手建了一门「零件测量」，结果把另外两个脚本的活库基线断言打红了）；
    #   ② 它证明的是「数据不同」，不是「接口按 course 过滤」。
    #   改成**自建 + 事务回滚**：建一门课 + 两个知识点，直接打
    #   `/knowledge/courses/{id}/nodes/`，证明返回的就是这门课的那两条，
    #   与课程 1 的集合不重合。跑完即回滚，活库一行不留。
    try:
        with transaction.atomic():
            from apps.knowledge.models import Chapter, Task

            base_course = (Course.objects.filter(org_id=admin.org_id or 1)
                           .order_by("id").first())
            # ★ `created_by` 必须给（2026-11-23，批次 B 一人一棵树）：
            #   课程的读/写都按创建者判，不给就等于造了一门「无主课程」——
            #   除管理员外谁都打不开，接口 404 而夹具以为自己在测别的。
            course = Course.objects.create(
                org_id=admin.org_id or 1, name="验收临时课（事务回滚）",
                code="ZF_V_N08", created_by=admin)
            # ★ `subject`/`seq`/`code` 都无默认值：漏一个就是 IntegrityError，
            #   而它发生在事务里，表现成「N08 用例抛异常」，看不出是字段缺了。
            chapter = Chapter.objects.create(
                course=course, name="验收章节", subject="专业课", seq=1)
            task = Task.objects.create(
                course=course, chapter=chapter, name="验收任务",
                code="ZF_V_N08_T", seq=1)
            mine = [
                # ★ 必须显式给 `course`：选择器按 `course_id` 过滤，
                #   只给 `task` 的话节点会「建成功、列表里没有」——
                #   而界面上看到的就是一个空下拉，不报错。
                # ★ 同样要 `created_by`：节点按创建者收窄（V-173）。
                KnowledgeNode.objects.create(
                    org_id=admin.org_id or 1, course=course, task=task,
                    created_by=admin,
                    name=f"验收知识点{i}", code=f"ZF_V_N08_{i}")
                for i in (1, 2)
            ]

            r = client.get(f"/api/v1/knowledge/courses/{course.id}/nodes/")
            check("按课程取知识点接口 200", r.status_code == 200,
                  f"{r.status_code} {getattr(r, 'data', '')}")
            got = [int((x or {}).get("id") or 0)
                   for x in ((r.data or {}).get("data") or {}).get("items", [])] \
                if isinstance(getattr(r, "data", None), dict) else []
            check("返回的正好是这门课的两个知识点",
                  sorted(got) == sorted(n.id for n in mine), str(got))

            if base_course and base_course.id != course.id:
                r2 = client.get(
                    f"/api/v1/knowledge/courses/{base_course.id}/nodes/")
                got2 = [int((x or {}).get("id") or 0)
                        for x in ((r2.data or {}).get("data") or {})
                        .get("items", [])] \
                    if isinstance(getattr(r2, "data", None), dict) else []
                check("课程 1 的列表里没有这两条（接口按 course 过滤，不是全量）",
                      not (set(got2) & {n.id for n in mine}),
                      f"交集={sorted(set(got2) & {n.id for n in mine})}")

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        check("N08 用例未抛异常", False, f"{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════════
    #  N09–N10：候选本身（2026-11-16 新增）
    #  ★ 这两条护的是「模型看不看得见知识点名」和「正确答案在不在候选里」。
    #    知识点推荐偏差大的两个真凶都在这一层，而界面上一切正常。
    # ══════════════════════════════════════════════════════════
    print("\n【N09 · 候选键名不被脱敏吃掉】")
    from apps.ingest import ai_assist  # noqa: PLC0415
    from apps.ai.masking import sanitize  # noqa: PLC0415

    asrc = (ROOT / "server/apps/ingest/ai_assist.py").read_text(encoding="utf-8")
    check("候选用 `node_name` 而不是裸 `name`（裸 name 命中 `name` 词根）",
          '"node_name": n.name' in asrc and '"name": n.name' not in asrc,
          "键名一旦漂回裸 name，模型只能看到 S93f96… 这种 token")
    sample = {
        "stem_text": "上极限尺寸减去其公称尺寸所得的代数差称为____",
        "question_type": "SINGLE_CHOICE",
        "options": [{"label": "A", "content_text": "极限偏差"}],
        "nodes": [{"node_id": 1, "code": "X-K1",
                   "node_name": "极限偏差与公差", "task_name": "认识尺寸公差"}],
    }
    clean, _mapping, masked_fields = sanitize(
        sample, org_id=admin.org_id or 1, persist_mapping=False)
    got_node = ((clean.data or {}).get("nodes") or [{}])[0]
    check("脱敏后知识点名还在（用的是真脱敏，不是桩）",
          got_node.get("node_name") == "极限偏差与公差" and not masked_fields,
          f"node_name={got_node.get('node_name')!r} 脱敏字段={masked_fields}")
    check("守卫能认出「名字被抹掉」的形态（正反两例）",
          ai_assist._candidates_lost_names(
              {"nodes": [{"node_id": 1, "person_ref": "S93f96"}]}) is True
          and ai_assist._candidates_lost_names(
              {"nodes": [{"node_id": 1, "node_name": "极限偏差"}]}) is False,
          "名字全丢 → True；有一条读得到 → False")
    check("丢掉名字时明确失败，不许把盲选结果当推荐",
          "AI_NODE_NAMES_MASKED" in asrc and "candidates_masked" in asrc,
          "守卫挂在 `_suggest_node`，编码进告警")
    warn_ts = (ROOT / "web/src/constants/ingestWarnings.ts").read_text(
        encoding="utf-8")
    check("新告警码有中文文案（不裸展示内部码）",
          "AI_NODE_NAMES_MASKED" in warn_ts,
          "web/src/constants/ingestWarnings.ts")

    print("\n【N10 · 候选不按 id 硬截断；超阀按章轮转】")
    try:
        from apps.knowledge.models import Chapter, Task  # noqa: PLC0415

        with transaction.atomic():
            org = admin.org_id or 1
            c = Course.objects.create(
                org_id=org, name="验收候选覆盖课", code="ZF_V_N10")
            for ci in range(3):
                ch = Chapter.objects.create(
                    org_id=org, course=c, subject="验收", seq=ci + 1,
                    name=f"验收章{ci + 1}")
                tk = Task.objects.create(
                    org_id=org, course=c, chapter=ch, seq=1,
                    name=f"验收任务{ci + 1}", code=f"ZF_V_N10-T{ci + 1}")
                for k in range(4):
                    KnowledgeNode.objects.create(
                        org_id=org, course=c, task=tk, subject="验收",
                        name=f"验收点{ci + 1}-{k + 1}",
                        code=f"ZF_V_N10-{ci + 1}-{k + 1}")
            qs = KnowledgeNode.objects.for_org(org).filter(
                task__isnull=False, course_id=c.id)

            saved = ai_assist.NODE_CANDIDATE_CEILING
            try:
                ai_assist.NODE_CANDIDATE_CEILING = 1000
                rows_all, ids_all = ai_assist._candidate_rows(qs, [c.id])
                ai_assist.NODE_CANDIDATE_CEILING = 6
                rows_cut, _ = ai_assist._candidate_rows(qs, [c.id])
                rows_cut2, _ = ai_assist._candidate_rows(qs, [c.id])
            finally:
                ai_assist.NODE_CANDIDATE_CEILING = saved

            check("范围内装得下就全给（12 条一条不少）",
                  len(rows_all) == 12 and ids_all == [c.id],
                  f"候选 {len(rows_all)} 条")
            chs = {getattr(n.task.chapter, "id", None) for n in rows_cut}
            check("超阀时按章轮转：三章都还有名额（不是 id 靠后的整章出局）",
                  len(rows_cut) == 6 and len(chs) == 3,
                  f"取 {len(rows_cut)} 条，覆盖 {len(chs)} 章")
            check("取样确定：同一输入两次同一 id 序列（模型才不会时好时坏）",
                  [n.id for n in rows_cut] == [n.id for n in rows_cut2],
                  f"{[n.id for n in rows_cut]} vs {[n.id for n in rows_cut2]}")
            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        check("N10 用例未抛异常", False, f"{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════════
    #  N11：成功分支的「写数据 / 写告警」必须同进同退（2026-11-16 实测）
    #  ★ 缘起：候选键名从 `name` 改成 `node_name` 后，成功路径末尾还留着
    #    `n['name']` —— `item["node_id"] = nid` **在它之前**已经执行，于是
    #    `KeyError` 抛出时数据已经变了：批量接口记 `node_fail`（27/27 全红），
    #    库里 `node_id` 却是新值，而且少了 `AI_SUGGESTED_NODE` 告警。
    #    老师侧表现：状态说失败，题目却"悄悄挂上了知识点"，没有「AI 建议」标记。
    #  ★ N09 的源码判据只查了**构造侧**（`"node_name": n.name`），
    #    查不到**读取侧**的 `n['name']` —— 所以这里补一条读取侧判据，
    #    再加一条真跑成功分支的行为判据。
    # ══════════════════════════════════════════════════════════
    print("\n【N11 · 成功分支：数据与告警同进同退】")
    try:
        from apps.knowledge.models import Chapter, Task  # noqa: PLC0415
        import re as _re  # noqa: PLC0415

        with transaction.atomic():
            org = admin.org_id or 1
            c = Course.objects.create(
                org_id=org, name="验收推荐成功分支课", code="ZF_V_N11")
            ch = Chapter.objects.create(
                org_id=org, course=c, subject="验收", seq=1, name="验收章")
            tk = Task.objects.create(
                org_id=org, course=c, chapter=ch, seq=1,
                name="验收任务", code="ZF_V_N11-T1")
            node = KnowledgeNode.objects.create(
                org_id=org, course=c, task=tk, subject="验收",
                name="上极限偏差与下极限偏差", code="ZF_V_N11-K1")

            real_call = ai_assist._call

            def fake_call(**_kw):
                return {
                    "ok": True,
                    "data": {"node_id": node.id, "confidence": 0.9,
                             "reason": "验收用假返回"},
                    "status": "SUCCESS", "call_log_id": None,
                    "provider": "fake", "model": "fake", "cost_yuan": 0.0,
                    "prompt_source": "fallback", "prompt_version": None,
                    "prompt_fallback": "", "candidates_masked": False,
                }

            item = {
                "stem_text": "上极限尺寸减去其公称尺寸所得的代数差称为____",
                "qtype": "SINGLE_CHOICE",
                "options": [{"label": "A", "content_text": "上极限偏差"}],
            }
            try:
                ai_assist._call = fake_call
                ok, code, detail = ai_assist._suggest_node(
                    org_id=org, teacher_id=None, item=item,
                    course_ids=[c.id])
            finally:
                ai_assist._call = real_call

            check("成功分支不抛异常（键名漏改会在写完 node_id 之后 KeyError）",
                  ok is True, f"ok={ok} code={code} detail={detail}")
            check("node_id 与 AI_SUGGESTED_NODE 告警同时到位",
                  item.get("node_id") == node.id
                  and any(str(w).startswith("AI_SUGGESTED_NODE")
                          for w in (item.get("warnings") or [])),
                  f"node_id={item.get('node_id')} warnings={item.get('warnings')}")
            check("告警文案带得出知识点名（不是空串 / 不是 KeyError 兜底）",
                  any("上极限偏差与下极限偏差" in str(w)
                      for w in (item.get("warnings") or [])),
                  str(item.get("warnings")))
            # ★ 必须**剥掉注释**再扫：这条判据的说明注释里就写着 `n['name']`
            #   这个反例字面量，不剥注释会让判据自己把自己判红（本项目已两次）。
            code_only = [ln.split("#", 1)[0] for ln in asrc.splitlines()]
            check("源码里没有读侧 `['name']` 残留（防回退到旧键名）",
                  not any(_re.search(r"\[[\"']name[\"']\]", ln)
                          for ln in code_only),
                  "候选 dict 只有 `node_name` 键，读取侧必须跟着改")
            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        check("N11 用例未抛异常", False, f"{type(exc).__name__}: {exc}")

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：" + "；".join(FAILS))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
