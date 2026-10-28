"""验收：真题 OCR 校对 + 采纳留痕（P1-1 / P1-2）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_ENGINE=postgres ZF_DB_PORT=15433 ZF_DB_PASSWORD=zhifou ZF_CACHE=locmem \
    <py3.12> scripts/verify_exam_proofread.py

★★ 这个脚本要证明的是「**改对了、留了痕、改错的时候不写**」：

    校对只出建议（字段不动）
      → 建议能定位到原文（不是模型说什么就是什么）
      → 数字/单位/运算符被改动的建议被丢
      → 采纳才写库，并留下「录入时的原文」与一条审计
      → 文本在校对后被改过时，采纳必须 409（**一个字都不许写**）

★ 为什么每条都值得单独钉：这一族的错全都**不抛异常**。
  · 偏移错位 → 改在段落里另一个位置，而改的是形近字，看不出
  · 没有审计 → 「谁把这道题改了」永远查不清
  · 没有 before → 「按原文统计」再也算不回来
  · 数字被改 → 「45 钢」变「46 钢」，整题作废但页面正常
  · 过期偏移放行 → 数据坏了，而且是最难发现的一种坏

★ 全程 `transaction.atomic()` + `set_rollback(True)`：机构、用户、卷、题、
  审计行一行都不落库，跑完零残留。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.ai.models import AICallLog, AIPromptTemplate  # noqa: E402
from apps.ai.prompt_baseline import BASELINES, PROOFREAD_OCR  # noqa: E402
from apps.ai.prompts import PROMPT_SCENES, scene_key  # noqa: E402
from apps.ai.routing import (  # noqa: E402
    ALL_TASKS,
    CITATION_EXEMPT_TASKS,
    DEFAULT_ROUTES,
    TEXT_TASKS,
)
from apps.audit.models import AuditAction, AuditLog  # noqa: E402
from apps.billing.services import grant_to_user  # noqa: E402
from apps.exam.models import ExamItem  # noqa: E402
from apps.knowledge.models import Course  # noqa: E402
from apps.org.models import Org, OrgType  # noqa: E402

PASS = 0
FAIL = 0
TAG = "pf_"

PAPERS = "/api/v1/exams/papers/"

STEM = "拧紧螺母后，螺纹未端不得露出被连接件表面。"
FIXED = "拧紧螺母后，螺纹末端不得露出被连接件表面。"


def check(label: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}")
    else:
        FAIL += 1
        print(f"  [FAIL] {label}   {extra}")


def data(resp):
    d = getattr(resp, "data", None)
    if isinstance(d, dict) and "data" in d:
        return d["data"]
    return d


def section(title: str) -> None:
    print(f"\n== {title} ==")


def main() -> int:
    from apps.ai.providers import EchoProvider, get_provider, register

    old_provider = get_provider("echo")

    def use_echo(script):
        p = EchoProvider(script=script)
        register(p)
        return p

    try:
        with transaction.atomic():
            run(use_echo)
            transaction.set_rollback(True)
    finally:
        register(old_provider)
    print(f"\n{'=' * 46}\nPASS {PASS} / FAIL {FAIL}")
    return 0 if FAIL == 0 else 1


def run(use_echo) -> None:
    # ── 造数据中心（自建，不依赖活库任何行）──
    org = Org.objects.create(name="柳市职校·校对", type=OrgType.SCHOOL)
    course = Course.objects.create(org=org, name="机械基础", code=f"{TAG}JXJC")
    teacher = User.objects.create_user(
        username=f"{TAG}t1", password="x", org=org,
        real_name="王老师", role=Role.TEACHER,
    )
    grant_to_user(org_id=org.id, user_id=teacher.id, amount=5000, period="2026-10")

    other_org = Org.objects.create(name="隔壁职校·校对", type=OrgType.SCHOOL)
    stranger = User.objects.create_user(
        username=f"{TAG}t2", password="x", org=other_org,
        real_name="李老师", role=Role.TEACHER,
    )

    c = APIClient()
    c.force_authenticate(user=teacher)
    c2 = APIClient()
    c2.force_authenticate(user=stranger)

    # ══════════════════════════════════════════════════════════
    section("S1 场景登记（四处必须同时说对）")

    check("proofread_ocr 在 PROMPT_SCENES", "proofread_ocr" in PROMPT_SCENES)
    check("proofread_ocr 在 TEXT_TASKS", "proofread_ocr" in TEXT_TASKS)
    check("proofread_ocr 有默认路由", "proofread_ocr" in DEFAULT_ROUTES)
    check(
        "proofread_ocr 豁免引用覆盖",
        "proofread_ocr" in CITATION_EXEMPT_TASKS,
        "不豁免 → 引用覆盖率被一条恒为 0 的记录拉低",
    )
    check(
        "场景表 == 任务表 - embed_text",
        set(PROMPT_SCENES) == (set(ALL_TASKS) - {"embed_text"}),
        f"差集 {sorted(set(PROMPT_SCENES) ^ (set(ALL_TASKS) - {'embed_text'}))}",
    )
    check(
        "基线自带这条模板且不挂术语表",
        PROOFREAD_OCR in BASELINES and PROOFREAD_OCR["glossary"] == {},
        "决策 3：不建术语表",
    )

    tpl = AIPromptTemplate.objects.filter(
        key=scene_key("proofread_ocr"), status="ACTIVE").first()
    check("库里已有 ACTIVE 模板（跑过 seed）", tpl is not None)
    check("模板正文提到两类 kind", bool(tpl and "GLYPH" in tpl.system_prompt
                                        and "CONTENT" in tpl.system_prompt))
    check(
        "模型只有一个候选且不降级",
        len(DEFAULT_ROUTES["proofread_ocr"]) == 1,
        "校对落到弱模型会把对的字改错，比不校对更糟",
    )

    # ══════════════════════════════════════════════════════════
    section("S2 造卷 + 建题")

    r = c.post(PAPERS, {
        "course_id": course.id, "title": f"{TAG}2024 期末",
        "exam_type": "SCHOOL", "year": 2024, "item_count": 2,
    }, format="json")
    check("建卷 201", r.status_code == 201, r.content[:200])
    paper_id = data(r)["id"]

    def make_item(**kw):
        payload = {
            "seq": 1, "question_type": "SHORT_ANSWER",
            "stem_text": STEM, "options": [],
            "answer_text": "螺纹末端应与螺母端面齐平。",
        }
        payload.update(kw)
        resp = c.post(f"{PAPERS}{paper_id}/items/", payload, format="json")
        assert resp.status_code == 201, resp.content
        return data(resp)

    def span_of(text: str, before: str, after: str, kind: str = "GLYPH") -> dict:
        i = text.index(before)
        return {"start": i, "end": i + len(before), "before": before,
                "after": after, "kind": kind, "reason": "形近字", "confidence": 0.9}

    # ══════════════════════════════════════════════════════════
    section("S3 校对只出建议，字段不动")

    item = make_item()
    use_echo([{"spans": [span_of(STEM, "未端", "末端")]}])
    r = c.post(f"/api/v1/exams/items/{item['id']}/proofread/",
               {"field": "stem"}, format="json")
    check("校对 200", r.status_code == 200, r.content[:200])
    d = data(r)
    check("status=OK", d["status"] == "OK", str(d.get("status")))
    check("一条字形建议", d["counts"] == {"glyph": 1, "content": 0}, str(d["counts"]))
    s = d["spans"][0] if d["spans"] else {}
    check("偏移能切出 before", d["text"][s.get("start", 0):s.get("end", 0)] == "未端",
          f"{s}")
    check("★ 字段未被改（校对不写库）",
          ExamItem.objects.get(pk=item["id"]).stem_text == STEM)
    check("★ 未采纳时 ai_applied 为空",
          ExamItem.objects.get(pk=item["id"]).ai_applied == {})
    check("有调用日志（成本可查）",
          AICallLog.objects.filter(task="proofread_ocr").exists())

    # ══════════════════════════════════════════════════════════
    section("S4 安全阀：动数字/单位 → 整条丢弃")

    stem2 = "45 钢的屈服强度为 355 MPa。"
    item2 = make_item(seq=2, stem_text=stem2)
    use_echo([{"spans": [span_of(stem2, "45", "46")]}])
    d = data(c.post(f"/api/v1/exams/items/{item2['id']}/proofread/",
                    {"field": "stem"}, format="json"))
    check("动数字的建议被丢", d["spans"] == [], str(d["spans"]))
    check("dropped.protected 记了 1", d["dropped"]["protected"] == 1,
          str(d["dropped"]))
    check("全被丢时带 ALL_DROPPED 警告",
          any("ALL_DROPPED" in w for w in d["warnings"]), str(d["warnings"]))

    # ══════════════════════════════════════════════════════════
    section("S5 脱敏后偏移仍落在原文上")

    from apps.ai.masking import sanitize

    stem3 = "柳市职业学校的阶梯轴，螺纹未端不得露出。"
    item3 = make_item(seq=3, stem_text=stem3)
    payload, _m, _n = sanitize(
        {"text": stem3, "field": "stem", "field_label": "题干",
         "course_name": "机械基础", "truncated": False},
        org_id=org.id, persist_mapping=False,
    )
    masked = payload.data["text"]
    check("校名被脱敏（长度变了）", masked != stem3, masked)
    i = masked.index("未端")
    use_echo([{"spans": [{"start": i, "end": i + 2, "before": "未端",
                          "after": "末端", "kind": "GLYPH",
                          "reason": "形近字", "confidence": 0.9}]}])
    d = data(c.post(f"/api/v1/exams/items/{item3['id']}/proofread/",
                    {"field": "stem"}, format="json"))
    ok = bool(d["spans"]) and d["text"][d["spans"][0]["start"]:d["spans"][0]["end"]] == "未端"
    check("★ 脱敏文本的偏移被换回原文偏移", ok, str(d["spans"]))

    # ══════════════════════════════════════════════════════════
    section("S6 采纳：写库 + 留原文 + 一条审计")

    use_echo([{"spans": [span_of(STEM, "未端", "末端")]}])
    d = data(c.post(f"/api/v1/exams/items/{item['id']}/proofread/",
                    {"field": "stem"}, format="json"))
    r = c.post(f"/api/v1/exams/items/{item['id']}/ai-apply/",
               {"field": "stem", "spans": d["spans"]}, format="json")
    check("采纳 200", r.status_code == 200, r.content[:300])

    db = ExamItem.objects.get(pk=item["id"])
    check("文本已改", db.stem_text == FIXED, db.stem_text)
    check("★ 留了录入时的原文", db.ai_applied.get("stem", {}).get("before") == STEM,
          str(db.ai_applied))
    log = AuditLog.objects.filter(
        action=AuditAction.EXAM_ITEM_AI_APPLY, target_id=item["id"]).first()
    check("记了一条审计", log is not None)
    check("ai_applied.audit_id 指回那条审计",
          bool(log) and db.ai_applied["stem"]["audit_id"] == log.id)
    check("审计 reason 带逐条摘要",
          bool(log) and "未端" in (log.reason or "") and "末端" in (log.reason or ""),
          (log.reason if log else ""))
    # ★★ 计数必须限定到**这道题**，不能全局 `count() == 1`。
    #   全局计数的分母里还有别的写入者：真机脚本（走真 HTTP、不回滚）
    #   每跑一次就留下一条已提交的审计行，历史数据也留在库里。
    #   第一版写成全局计数，在本轮全量里被判红 —— 那不是并发问题，
    #   是断言写错了对象（分不清「本题采纳一次」与「全库只有一条采纳」）。
    mine = AuditLog.objects.filter(
        action=AuditAction.EXAM_ITEM_AI_APPLY, target_id=item["id"])
    check("这道题上只有一条审计（一次采纳 = 一条）", mine.count() == 1,
          f"{mine.count()} 条")
    check("审计 reason 不超 200 字",
          bool(log) and len(log.reason or "") <= 200, str(len(log.reason or "")))

    # ══════════════════════════════════════════════════════════
    section("S7 二次采纳不覆盖第一次的 before")

    before_cnt = mine.count()
    j = FIXED.index("拧紧")
    c.post(f"/api/v1/exams/items/{item['id']}/ai-apply/",
           {"field": "stem", "spans": [{
               "start": j, "end": j + 2, "before": "拧紧", "after": "拧紧",
               "kind": "GLYPH"}]}, format="json")
    db = ExamItem.objects.get(pk=item["id"])
    check("before 仍是录入原文", db.ai_applied["stem"]["before"] == STEM)
    check("无变化时不新增审计", mine.count() == before_cnt,
          f"{mine.count()} vs {before_cnt}")

    # ══════════════════════════════════════════════════════════
    section("S8 过期建议必须 409（一个字都不许写）")

    item4 = make_item(seq=4, stem_text=STEM)
    stale = span_of(STEM, "未端", "末端")
    # 老师在校对之后手改了题干
    c.patch(f"/api/v1/exams/items/{item4['id']}/",
            {"stem_text": "拧紧螺母后，螺纹末端不得露出被连接件表面（已改写）。"},
            format="json")
    r = c.post(f"/api/v1/exams/items/{item4['id']}/ai-apply/",
               {"field": "stem", "spans": [stale]}, format="json")
    check("过期偏移 → 409", r.status_code == 409, f"{r.status_code} {r.content[:200]}")
    check("提示要重新校对", "重新校对" in r.content.decode("utf-8"))
    check("★ 文本一个字都没被写",
          ExamItem.objects.get(pk=item4["id"]).stem_text.endswith("（已改写）。"))

    # ══════════════════════════════════════════════════════════
    section("S9 服务端二次拦截受保护 token")

    item5 = make_item(seq=5, stem_text=stem2)
    k = stem2.index("45")
    r = c.post(f"/api/v1/exams/items/{item5['id']}/ai-apply/",
               {"field": "stem", "spans": [{
                   "start": k, "end": k + 2, "before": "45", "after": "46",
                   "kind": "GLYPH"}]}, format="json")
    check("动数字 → 400", r.status_code == 400, f"{r.status_code} {r.content[:200]}")
    check("文本未变", ExamItem.objects.get(pk=item5["id"]).stem_text == stem2)

    # ══════════════════════════════════════════════════════════
    section("S10 越权与参数校验")

    r = c2.post(f"/api/v1/exams/items/{item['id']}/proofread/",
                {"field": "stem"}, format="json")
    check("别机构校对 → 404", r.status_code == 404, str(r.status_code))
    r = c2.post(f"/api/v1/exams/items/{item['id']}/ai-apply/",
                {"field": "stem", "spans": [{
                    "start": 0, "end": 2, "before": "拧紧", "after": "宁紧",
                    "kind": "GLYPH"}]}, format="json")
    check("别机构采纳 → 404", r.status_code == 404, str(r.status_code))

    r = c.post(f"/api/v1/exams/items/{item['id']}/proofread/",
               {"field": "answer_text"}, format="json")
    check("未知字段名 → 400", r.status_code == 400, str(r.status_code))
    r = c.post(f"/api/v1/exams/items/{item['id']}/ai-apply/",
               {"field": "stem", "spans": []}, format="json")
    check("空 spans → 400", r.status_code == 400, str(r.status_code))
    r = c.post(f"/api/v1/exams/items/{item['id']}/proofread/",
               {"field": "analysis"}, format="json")
    check("空字段校对 → 400（不是返回空建议）", r.status_code == 400,
          str(r.status_code))

    # ══════════════════════════════════════════════════════════
    section("S11 选项字段（option:<label>）")

    item6 = make_item(
        seq=6, question_type="SINGLE_CHOICE",
        options=[{"label": "A", "text": "未端齐平"},
                 {"label": "B", "text": "露出 3 牙"}],
        answer_text="A",
    )
    use_echo([{"spans": [span_of("未端齐平", "未端", "末端")]}])
    d = data(c.post(f"/api/v1/exams/items/{item6['id']}/proofread/",
                    {"field": "option:A"}, format="json"))
    check("选项校对 200 且有 1 条", len(d["spans"]) == 1, str(d["spans"]))
    r = c.post(f"/api/v1/exams/items/{item6['id']}/ai-apply/",
               {"field": "option:A", "spans": d["spans"]}, format="json")
    check("选项采纳 200", r.status_code == 200, r.content[:200])
    db = ExamItem.objects.get(pk=item6["id"])
    check("只改了那一个选项", db.options[0]["text"] == "末端齐平", str(db.options))
    check("题干没被动", db.stem_text == STEM)
    check("留痕键名是 option:A", "option:A" in db.ai_applied, str(db.ai_applied))
    r = c.post(f"/api/v1/exams/items/{item6['id']}/proofread/",
               {"field": "option:Z"}, format="json")
    check("不存在的选项 → 400", r.status_code == 400, str(r.status_code))


if __name__ == "__main__":
    sys.exit(main())
