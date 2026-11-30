"""验收：题库双轨（计划 U11 模型与回填 / U12 可见性收口）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_DB_PASSWORD=zhifou ZF_DB_ENGINE=pg \
    <py3.12> scripts/verify_question_bank.py

★★ 这个脚本要拦住的是**两个方向的错**，而它们看起来完全不同：

    ① 漏放开  —— 公共题在别的机构看不见。老师抱怨「公共库是空的」，
                 而数据库里明明有 200 道已审核的题。
                 成因几乎总是：某处取数没走 `for_org()`。

    ② 漏收紧  —— 公共题在**不该看见**的地方被看见 / 被改。
                 后果是跨机构泄露未审内容，或一校老师改了另一校提交、
                 平台已审核的题。成因几乎总是：某处写路径复用了读路径的取数。

  所以下面每一组都是「同一道题，从两个机构的视角各看一遍」。
  只测一个机构是测不出这两个方向的——那正是 R1 风险点。

★★ 全部在 `transaction.atomic()` 里跑并 `set_rollback(True)`：
   造出来的机构、用户、题目一行都不落库。**不要在清理里删数据**——
   删不干净会留下「机构 2 有 0 道题但有一个默认题库」这种脏状态，
   第二次跑就会看到不一样的数字。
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

from django.db import IntegrityError, connection, transaction  # noqa: E402
from django.db.models import Count, F  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.common.constants import QuestionStatus  # noqa: E402
from apps.org.models import Org, OrgType  # noqa: E402
from apps.org.services import OrgService  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    Question,
    QuestionBank,
    QuestionBankKind,
)
from apps.questionbank.selectors import QuestionSelector  # noqa: E402
from apps.questionbank.services import (  # noqa: E402
    QuestionBankService,
    QuestionService,
)

PASS = 0
FAIL = 0
ORG_ID = 1
TAG = "qbv_"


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


def raw(resp):
    """错误响应要读**未拆包装**的 `resp.data`。

    ★ 这一处踩过：成功响应的 `resp.data` 就是业务体，
      而错误响应是 `{code, message, data:{detail}}` —— 用 `data()` 拆一层之后
      `code` 就丢了，于是「拒绝码对不对」这类断言永远拿到空字符串、
      永远失败，看起来像业务没写对。**两种形状必须分开取。**
    """
    return getattr(resp, "data", None)


def code_of(resp) -> str:
    d = raw(resp)
    if isinstance(d, dict):
        return str(d.get("code") or "")
    return ""


def detail_of(resp) -> str:
    d = raw(resp)
    if isinstance(d, dict):
        extra = d.get("data")
        det = extra.get("detail") if isinstance(extra, dict) else None
        return str(det or d.get("message") or "")
    return ""


def rows_of(resp) -> list:
    d = data(resp)
    if isinstance(d, list):
        return d
    if isinstance(d, dict):
        for key in ("items", "results"):
            if isinstance(d.get(key), list):
                return d[key]
    return []


def total_of(resp) -> int | None:
    d = data(resp)
    if isinstance(d, dict):
        if "count" in d:
            return int(d["count"])
        if "total" in d:
            return int(d["total"])
    return None


def new_school(name: str) -> Org:
    return Org.objects.create(
        name=name, short_name=name[:6], type=OrgType.SCHOOL, status="ACTIVE",
        ai_config={}, grading_config={"student_no_default_digits": 8},
        quota_config={},
    )


def main() -> int:
    print("=" * 74)
    print("  题库双轨验收（U11 模型与回填 · U12 可见性收口）")
    print("=" * 74)

    if connection.settings_dict["ENGINE"].endswith("sqlite3"):
        print("  [FAIL] 必须在 PostgreSQL 上跑（sqlite 是空壳副本，数据对不上）")
        return 2

    school = User.objects.filter(
        role=Role.ORG_ADMIN, org_id=ORG_ID, deleted_at__isnull=True).first()
    if school is None:
        print("  [FAIL] 缺少学校平台账户（admin / ORG_ADMIN）")
        return 2
    course = (
        Question.objects.filter(org_id=ORG_ID, course__isnull=False)
        .values_list("course_id", flat=True).first()
    )
    if course is None:
        print("  [FAIL] org 1 没有带课程的题目，无法造验收数据")
        return 2

    with transaction.atomic():
        # ══════════════════════════════════════════════════
        print("\n【U11-1】结构与存量回填")
        # ══════════════════════════════════════════════════
        platform_orgs = list(Org.objects.filter(type=OrgType.PLATFORM))
        check("★ 平台机构行存在", len(platform_orgs) == 1, f"{len(platform_orgs)} 行")
        pf = platform_orgs[0] if platform_orgs else None
        check("★ 平台机构 type=PLATFORM", pf is not None and pf.type == "PLATFORM")

        pub = QuestionBankService.public_bank()
        check("★ 公共库存在", pub is not None)
        check("★★ 公共库挂在平台机构行上",
              pub is not None and pf is not None and pub.org_id == pf.id,
              f"bank.org={getattr(pub, 'org_id', None)} platform={pf and pf.id}")
        check("★ 公共库 kind=PUBLIC",
              pub is not None and pub.kind == QuestionBankKind.PUBLIC)

        total_all = Question._base_manager.count()
        null_bank = Question._base_manager.filter(bank__isnull=True).count()
        check(f"★★ 1946 道题全有 bank_id（含软删，共 {total_all} 道）",
              null_bank == 0, f"{null_bank} 道没有题库")

        # 私有题的 org 必须与库的 org 一致（不变式 1）
        mismatched = (
            Question._base_manager
            .filter(bank__kind=QuestionBankKind.PRIVATE)
            .exclude(org_id=F("bank__org_id"))
            .count()
        )
        check("★★ 私有题 org_id 与所属库 org_id 一致", mismatched == 0,
              f"{mismatched} 道不一致")

        # 每机构恰一个默认私有库
        dup_default = list(
            QuestionBank.objects.filter(kind=QuestionBankKind.PRIVATE, is_default=True)
            .values("org_id").annotate(n=Count("id")).filter(n__gt=1)
        )
        check("★★ 每机构只有一个默认私有库", not dup_default, str(dup_default))

        # ══════════════════════════════════════════════════
        print("\n【U11-2】建题落库规则")
        # ══════════════════════════════════════════════════
        b1 = QuestionBankService.ensure_default_private(ORG_ID)
        b2 = QuestionBankService.ensure_default_private(ORG_ID)
        check("★★ ensure_default_private 幂等（两次同一行）", b1.id == b2.id,
              f"{b1.id} vs {b2.id}")

        # ★★ 建题必须带创建人（V-189）：漏传会写出「对谁都不显示」的无主题。
        #   这条断言守的是「不静默降级」——宁可建题失败，也不要造出隐形题。
        no_author = None
        try:
            QuestionService.create_question(
                org_id=ORG_ID, course_id=course, question_type="TRUE_FALSE",
                stem_text=f"{TAG}不传创建人应被拒", answer={"value": True},
                check_duplicate=False,
            )
        except Exception as exc:  # noqa: BLE001
            no_author = exc
        check("★★ 建题不传创建人被拒（不许造无主的题）",
              no_author is not None and "创建人" in str(no_author),
              f"exc={no_author}")

        q_default = QuestionService.create_question(
            org_id=ORG_ID, course_id=course, question_type="TRUE_FALSE",
            stem_text=f"{TAG}建题未指定题库应落默认私有库", answer={"value": True},
            check_duplicate=False, created_by_id=school.id,
        )
        check("★★ 建题未指定题库 → 落本机构默认私有库",
              q_default.bank_id == b1.id,
              f"bank_id={q_default.bank_id} 期望 {b1.id}")

        q_custom = QuestionService.create_question(
            org_id=ORG_ID, course_id=course, question_type="TRUE_FALSE",
            stem_text=f"{TAG}建题指定本机构空私有库", answer={"value": True},
            check_duplicate=False, bank_id=b1.id, created_by_id=school.id,
        )
        check("★ 显式指定本机构私有库 → 落该库", q_custom.bank_id == b1.id)

        # 造一个「别人的私有库」：另一个机构
        other = new_school(f"{TAG}第二学校")
        other_teacher = User.objects.create_user(
            username=f"{TAG}t2", password="Tmp@12345678", real_name="验收他校教师",
            role=Role.TEACHER, org_id=other.id,
        )
        other_bank = QuestionBankService.ensure_default_private(other.id)
        check("★ 他校默认库与本机构默认库不是同一行", other_bank.id != b1.id)

        r_bad = None
        try:
            QuestionService.create_question(
                org_id=ORG_ID, course_id=course, question_type="TRUE_FALSE",
                stem_text=f"{TAG}传别人的 bank_id", answer={"value": True},
                check_duplicate=False, bank_id=other_bank.id,
                # ★ 带上创建人：这条断言期望**因「跨机构库」被拒**。
                #   不传 created_by_id 会因「缺创建人」先抛错，
                #   断言照样通过，但验的已经不是它想验的那件事。
                created_by_id=school.id,
            )
        except Exception as exc:  # noqa: BLE001
            r_bad = exc
        check("★★ 传他校的 bank_id 被拒（不能把题挂到别人库）",
              r_bad is not None, "没有抛错，题被挂到别的机构库上了")

        r_pub_bank = None
        try:
            QuestionService.create_question(
                org_id=ORG_ID, course_id=course, question_type="TRUE_FALSE",
                stem_text=f"{TAG}传公共库 id", answer={"value": True},
                check_duplicate=False, bank_id=pub.id,
                created_by_id=school.id,
            )
        except Exception as exc:  # noqa: BLE001
            r_pub_bank = exc
        check("★★ 直接建进公共库被拒（必须先下载/提交流程）",
              r_pub_bank is not None, "没有抛错")

        # DB 级：第二个默认库
        db_guard = False
        try:
            with transaction.atomic():
                QuestionBank.objects.create(
                    org_id=ORG_ID, kind=QuestionBankKind.PRIVATE,
                    name=f"{TAG}第二个默认库", is_default=True,
                )
        except IntegrityError:
            db_guard = True
        check("★★ DB 层拦住第二个默认私有库（部分唯一索引生效）", db_guard)

        # ══════════════════════════════════════════════════
        print("\n【U12-1】造双轨数据：1 道公共已审 + 1 道公共待审 + 1 道公共草稿")
        # ══════════════════════════════════════════════════
        def make_public(stem: str, status: str) -> Question:
            q = QuestionService.create_question(
                org_id=ORG_ID, course_id=course, question_type="TRUE_FALSE",
                stem_text=stem, answer={"value": True}, check_duplicate=False,
                created_by_id=other_teacher.id,
            )
            q.org_id = pf.id
            q.bank_id = pub.id
            q.status = status
            q.save(update_fields=["org", "bank", "status", "updated_at"])
            return q

        q_pub_ok = make_public(f"{TAG}公共库已审核题", QuestionStatus.APPROVED)
        q_pub_pending = make_public(f"{TAG}公共库待审题", QuestionStatus.PENDING_REVIEW)
        q_pub_draft = make_public(f"{TAG}公共库草稿题", QuestionStatus.DRAFT)
        q_priv = QuestionService.create_question(
            org_id=ORG_ID, course_id=course, question_type="TRUE_FALSE",
            stem_text=f"{TAG}本机构私有题", answer={"value": True},
            check_duplicate=False, created_by_id=school.id,
        )
        check("★ 测试数据就位（公共题 org 指向平台行）",
              q_pub_ok.org_id == pf.id and q_pub_ok.bank_id == pub.id)

        # 目标机构：另一个学校（模拟「外校老师」）
        partner = new_school(f"{TAG}外校")
        partner_admin = User.objects.create_user(
            username=f"{TAG}pa", password="Tmp@12345678", real_name="外校管理员",
            role=Role.ORG_ADMIN, org_id=partner.id,
        )
        c_partner = APIClient()
        c_partner.force_authenticate(user=partner_admin)
        c_school = APIClient()
        c_school.force_authenticate(user=school)

        # ══════════════════════════════════════════════════
        print("\n【U12-2】for_org 收口：两个方向各看一遍")
        # ══════════════════════════════════════════════════
        def visible(org_id: int, qid: int) -> bool:
            return Question.objects.for_org(org_id).filter(pk=qid).exists()

        check("★★ 公共已审题：本院可见", visible(ORG_ID, q_pub_ok.id))
        check("★★ 公共已审题：外校可见（双轨的核心）", visible(partner.id, q_pub_ok.id))
        check("★★ 公共待审题：本院也不可见（本院不是它所属机构）",
              not visible(ORG_ID, q_pub_pending.id))
        check("★★ 公共待审题：外校不可见（未审核不放行）",
              not visible(partner.id, q_pub_pending.id))
        check("★★ 公共草稿题：外校不可见", not visible(partner.id, q_pub_draft.id))
        check("★★ 本机构私有题：本院可见", visible(ORG_ID, q_priv.id))
        check("★★ 本机构私有题：外校不可见（不能泄露）",
              not visible(partner.id, q_priv.id))

        check("★★ usable_for_paper 不含公共已审题（决策 3：先下载）",
              not Question.objects.for_org(ORG_ID).usable_for_paper()
              .filter(pk=q_pub_ok.id).exists())
        check("★ private_only 排除公共已审题",
              not Question.objects.for_org(ORG_ID).private_only()
              .filter(pk=q_pub_ok.id).exists())
        check("★ private_only 含本机构私有题",
              Question.objects.for_org(ORG_ID).private_only()
              .filter(pk=q_priv.id).exists())

        # ══════════════════════════════════════════════════
        print("\n【U12-3】接口层：list 的 bank 参数")
        # ══════════════════════════════════════════════════
        r_priv = c_partner.get(
            "/api/v1/questions/?keyword=" + TAG + "&page_size=50")
        r_pub = c_partner.get("/api/v1/questions/?bank=public&page_size=1")
        r_all = c_partner.get(
            "/api/v1/questions/?bank=public&keyword=" + TAG + "&page_size=50")
        priv_ids = {int(x["id"]) for x in rows_of(r_priv)}
        check("★★ 外校默认列表（private）不含公共题",
              q_pub_ok.id not in priv_ids,
              f"默认列表里出现了公共题 #{q_pub_ok.id}：{sorted(priv_ids)[:5]}")
        check("★★ 外校 bank=public 能搜到公共已审题",
              any(int(x["id"]) == q_pub_ok.id for x in rows_of(r_all)),
              f"返回 {len(rows_of(r_all))} 行：{[x.get('id') for x in rows_of(r_all)][:5]}")
        ids_pub = {int(x["id"]) for x in rows_of(r_all)}
        check("★★ 公共 Tab 不含待审/草稿",
              q_pub_pending.id not in ids_pub and q_pub_draft.id not in ids_pub)

        r_us = c_partner.get(
            "/api/v1/questions/?bank=public&only_usable=1&page_size=1")
        check("★★ 公共 + only_usable 明确报 400（不是返回空列表）",
              r_us.status_code == 400, f"HTTP {r_us.status_code}")
        r_badparam = c_partner.get("/api/v1/questions/?bank=xxx&page_size=1")
        check("★ bank 参数非法 → 400", r_badparam.status_code == 400,
              f"HTTP {r_badparam.status_code}")

        # ══════════════════════════════════════════════════
        print("\n【U12-4】写路径不能命中公共题")
        # ══════════════════════════════════════════════════
        r_get = c_partner.get(f"/api/v1/questions/{q_pub_ok.id}/")
        check("★ 外校能查看公共已审题详情（只读）",
              r_get.status_code == 200, f"HTTP {r_get.status_code}")
        r_get_pending = c_partner.get(f"/api/v1/questions/{q_pub_pending.id}/")
        check("★★ 外校看不到待审题详情（404）",
              r_get_pending.status_code == 404, f"HTTP {r_get_pending.status_code}")

        r_patch = c_partner.patch(
            f"/api/v1/questions/{q_pub_ok.id}/",
            {"stem_text": f"{TAG}外校试图改公共题"}, format="json")
        check("★★ 外校 PATCH 公共题被拒（409）",
              r_patch.status_code == 409,
              f"HTTP {r_patch.status_code} {code_of(r_patch)}")
        check("★★ 拒绝码是 QUESTION_BANK.INVALID_STATE",
              code_of(r_patch) == "QUESTION_BANK.INVALID_STATE", code_of(r_patch))
        check("★★ 拒绝消息提示「下载到本校私有库」",
              "下载" in detail_of(r_patch), detail_of(r_patch))
        r_after = c_school.get(f"/api/v1/questions/{q_pub_ok.id}/")
        check("★★ 被拒之后题干没被改动",
              (data(r_after) or {}).get("stem_text") == q_pub_ok.stem_text,
              str((data(r_after) or {}).get("stem_text"))[:40])

        r_del = c_partner.delete(
            f"/api/v1/questions/{q_pub_ok.id}/", {}, format="json")
        check("★★ 外校 DELETE 公共题被拒（409）",
              r_del.status_code == 409,
              f"HTTP {r_del.status_code} {code_of(r_del)}")

        r_mark = c_partner.post(
            f"/api/v1/questions/{q_pub_ok.id}/mark-difficulty/",
            {"difficulty": 4}, format="json")
        check("★★ 外校给公共题打难度标被拒",
              r_mark.status_code in (400, 404, 409),
              f"HTTP {r_mark.status_code}")

        # ══════════════════════════════════════════════════
        print("\n【U12-5】静态检查：除 questionbank 外无人直查 Question.org_id")
        # ══════════════════════════════════════════════════
        #: 这条断言是给「半年后的人」看的：他很可能为了赶进度，
        #: 在某个新模块里写 `Question.objects.filter(org_id=...)`，
        #: 于是那个模块永远看不到公共题（漏放开），或者绕过了 `private_only()`
        #: （漏收紧）。两种错都不会报错。
        #:
        #: ★ 用 AST 而不是正则扫全文：正则会把**注释与文档字符串**里的示例
        #:   当成真代码（`paper/selectors.py` 的模块注释里就写着
        #:   「业务代码里出现 `Question.objects.filter(...)` 一律视为缺陷」，
        #:   正则版本会把这句话本身报成违规）。
        import ast

        def _root_name(node) -> str | None:
            while isinstance(node, ast.Attribute):
                node = node.value
            return node.id if isinstance(node, ast.Name) else None

        offenders: list[str] = []
        apps_dir = ROOT / "server" / "apps"
        for path in apps_dir.rglob("*.py"):
            rel = path.relative_to(ROOT / "server").as_posix()
            if rel.startswith("apps/questionbank/") or "/migrations/" in rel:
                continue
            # ★ 单元测试豁免：测试要**造**数据，天然得直接碰 QuerySet
            #   （`Question.objects.filter(org_id=...)` 在测试里是正确的，
            #   它必须显式带 org 才能隔离）。这条守卫的目的是「业务模块不许
            #   绕过 `for_org`」，测试不对外提供服务，不该被算作违规。
            #   ★ 反过来说：如果哪天在 `apps/*/services.py` / `views.py` /
            #   `selectors.py` 里出现，照旧报红 —— 豁免只针对 tests。
            if "/tests/" in rel or path.name.startswith("test_"):
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Attribute):
                    continue
                # Question.objects.<attr>，其中 <attr> 绕过 for_org
                if node.attr not in {"filter", "all_orgs", "get_queryset",
                                     "exclude", "update", "create"}:
                    continue
                inner = node.value
                if (isinstance(inner, ast.Attribute) and inner.attr == "objects"
                        and _root_name(inner) == "Question"):
                    offenders.append(f"{rel}:{node.lineno}  Question.objects.{node.attr}")
        check("★★ 无模块绕过 for_org 直查/直改 Question", not offenders,
              "\n           " + "\n           ".join(offenders[:8]))

        # ══════════════════════════════════════════════════
        print("\n【U13】教师提交到公共库")
        # ══════════════════════════════════════════════════
        from apps.knowledge.models import Course, KnowledgeNode
        from apps.questionbank.models import QuestionKnowledge

        course_obj = Course.objects.for_org(ORG_ID).filter(pk=course).first()
        node = KnowledgeNode.objects.for_org(ORG_ID).filter(
            course_id=course, task__isnull=False).order_by("code").first() \
            or KnowledgeNode.objects.for_org(ORG_ID).filter(
                course_id=course).order_by("code").first()
        check("★ 验收环境具备课程与知识点", course_obj is not None and node is not None)
        if course_obj is None or node is None:
            print("  [FAIL] 缺少课程/知识点，U13-U15 无法继续")
            transaction.set_rollback(True)
            return 2

        submitter = User.objects.create_user(
            username=f"{TAG}sub", password="Tmp@12345678", real_name="提交教师",
            role=Role.TEACHER, org_id=ORG_ID,
        )
        c_submitter = APIClient()
        c_submitter.force_authenticate(user=submitter)

        q_src = QuestionService.create_question(
            org_id=ORG_ID, course_id=course, question_type="TRUE_FALSE",
            stem_text=f"{TAG}待提交到公共库的题", answer={"value": True},
            check_duplicate=False, created_by_id=submitter.id,
            task_id=node.task_id if node else None,
        )
        QuestionKnowledge.objects.create(
            org_id=ORG_ID, question=q_src, knowledge_node=node,
            is_primary=True, source="TEACHER",
        )

        r_sub = c_submitter.post(
            f"/api/v1/questions/{q_src.id}/submit-to-public/",
            {"note": "这道题覆盖销的定位作用"}, format="json")
        check("★★ 教师提交自己的题 → 201",
              r_sub.status_code == 201, f"HTTP {r_sub.status_code} {code_of(r_sub)}")
        sub_body = data(r_sub) or {}
        pub2_id = sub_body.get("public_question_id")
        check("★★ 返回公共副本 id 与状态", bool(pub2_id)
              and sub_body.get("status") == QuestionStatus.PENDING_REVIEW,
              str(sub_body)[:120])

        pub2 = Question._base_manager.filter(pk=pub2_id).first() if pub2_id else None
        check("★★ 公共副本挂在平台机构 + 公共库",
              pub2 is not None and pub2.org_id == pf.id and pub2.bank_id == pub.id,
              f"org={getattr(pub2, 'org_id', None)}")
        check("★★ 私有原件**仍在原处**（复制而非移动）",
              Question.objects.for_org(ORG_ID).private_only()
              .filter(pk=q_src.id).exists())
        check("★ 原件状态未变", 
              Question._base_manager.get(pk=q_src.id).status == QuestionStatus.DRAFT)
        check("★★ 选项被一起复制（判断题补的规范选项）",
              pub2 is not None and pub2.options.count() == q_src.options.count(),
              f"{pub2 and pub2.options.count()} vs {q_src.options.count()}")
        check("★★ 知识点**不复制**，但 code 记进 source_ref",
              pub2 is not None and pub2.knowledge_links.count() == 0
              and node.code in ((pub2.source_ref or {}).get("source_node_codes") or []),
              str((pub2.source_ref or {}).get("source_node_codes") if pub2 else None))
        check("★ 作答统计被清零（不带本校实测数据进公共库）",
              pub2 is not None and pub2.answer_count == 0)

        r_dup_submit = c_submitter.post(
            f"/api/v1/questions/{q_src.id}/submit-to-public/", {}, format="json")
        check("★★ 重复提交同一道题 → 409（审核队列不该出现重复题）",
              r_dup_submit.status_code == 409,
              f"HTTP {r_dup_submit.status_code} {code_of(r_dup_submit)}")

        r_sub_other = c_submitter.post(
            f"/api/v1/questions/{q_priv.id}/submit-to-public/", {}, format="json")
        check("★★ 提交别人创建的题 → 403",
              r_sub_other.status_code == 403,
              f"HTTP {r_sub_other.status_code} {code_of(r_sub_other)}")

        r_sub_by_admin = c_school.post(
            f"/api/v1/questions/{q_src.id}/submit-to-public/", {}, format="json")
        check("★★ 机构管理员可以代提交（已提交过 → 409，说明权限已放行）",
              r_sub_by_admin.status_code == 409,
              f"HTTP {r_sub_by_admin.status_code} {code_of(r_sub_by_admin)}")

        r_sub_public = c_submitter.post(
            f"/api/v1/questions/{q_pub_ok.id}/submit-to-public/", {}, format="json")
        check("★ 把公共题再提交一次 → 拒绝（写路径只认私有题）",
              r_sub_public.status_code in (400, 403, 409),
              f"HTTP {r_sub_public.status_code}")

        # ══════════════════════════════════════════════════
        print("\n【U14】平台管理员审核队列")
        # ══════════════════════════════════════════════════
        sysadmin = User.objects.filter(
            role=Role.PLATFORM_ADMIN, is_active=True).order_by("id").first()
        check("★ 存在平台管理员账号", sysadmin is not None)
        c_admin = APIClient()
        c_admin.force_authenticate(user=sysadmin)

        # ★ 批次 E / D3 改了这里的权限口径：学校平台账户**可以**进审核队列
        #   （他在界面上自称「平台管理员」，不给入口等于审核只有 sysadmin 一人），
        #   但范围必须钉在**本校提交的**上。所以断言从「403」升级为
        #   「200 + scope_org_id 是自己 + 行里没有别校的」——后者才是真正的安全要求，
        #   只断言 403 反而在放开之后什么都没验证到。
        r_q_school = c_school.get(
            "/api/v1/questions/public/review-queue/?limit=200")
        qb_school = data(r_q_school) or {}
        check("★★ 机构管理员能进审核队列（D3：界面上他就是平台管理员）",
              r_q_school.status_code == 200, f"HTTP {r_q_school.status_code}")
        check("★★ 机构管理员的队列被钉在本校（scope_org_id = 自己机构）",
              qb_school.get("scope_org_id") == ORG_ID,
              f"scope_org_id={qb_school.get('scope_org_id')} 期望 {ORG_ID}")
        check("★★ 队列里没有别校的提交（只看本校，不是同行大锅饭）",
              all(int(i.get("submitted_from_org_id") or 0) == ORG_ID
                  for i in (qb_school.get("items") or [])),
              str([(i.get("id"), i.get("submitted_from_org_id"))
                   for i in (qb_school.get("items") or [])][:5]))
        r_q_school_forged = c_school.get(
            "/api/v1/questions/public/review-queue/"
            f"?submitting_org_id={partner.id}&limit=200")
        check("★★ 自报别校 org_id 无效（参数被登录身份覆盖）",
              (data(r_q_school_forged) or {}).get("scope_org_id") == ORG_ID,
              f"HTTP {r_q_school_forged.status_code} "
              f"scope={(data(r_q_school_forged) or {}).get('scope_org_id')}")

        r_q = c_admin.get("/api/v1/questions/public/review-queue/?limit=200")
        check("★★ 平台管理员能取审核队列", r_q.status_code == 200,
              f"HTTP {r_q.status_code}")
        qb = data(r_q) or {}
        items = qb.get("items") or []
        stats = qb.get("stats") or {}
        check("★★ 队列里有刚提交的题",
              any(int(i["id"]) == pub2_id for i in items),
              f"共 {len(items)} 条")
        check("★★ 队列项带来源机构名（审核员要知道谁提交的）",
              all("submitted_from_org_name" in i for i in items))
        check("★★ 队列项带等待时长（R7 堆积可见）",
              all(i.get("waiting_hours") is not None for i in items))
        check("★ stats 四态齐全",
              set(stats) >= {"pending", "approved", "rejected", "archived", "total"},
              str(stats))
        check("★★ stats.pending 与队列 total 一致",
              stats.get("pending") == qb.get("total"),
              f"{stats.get('pending')} vs {qb.get('total')}")

        r_rej_no_reason = c_admin.post(
            f"/api/v1/questions/public/{pub2_id}/review/",
            {"action": "REJECT"}, format="json")
        check("★★ 驳回不填理由 → 400 且码为 REASON_REQUIRED",
              r_rej_no_reason.status_code == 400
              and code_of(r_rej_no_reason) == "QUESTION_BANK.REASON_REQUIRED",
              f"HTTP {r_rej_no_reason.status_code} {code_of(r_rej_no_reason)}")

        r_appr = c_admin.post(
            f"/api/v1/questions/public/{pub2_id}/review/",
            {"action": "APPROVE", "reason": "内容可用"}, format="json")
        check("★★ 通过审核 → 200", r_appr.status_code == 200,
              f"HTTP {r_appr.status_code} {code_of(r_appr)}")
        check("★★ 状态变为 APPROVED",
              Question._base_manager.get(pk=pub2_id).status == QuestionStatus.APPROVED)
        check("★★ 通过后外校立刻可见（for_org 只放行 APPROVED）",
              Question.objects.for_org(partner.id).filter(pk=pub2_id).exists())

        r_appr2 = c_admin.post(
            f"/api/v1/questions/public/{pub2_id}/review/",
            {"action": "APPROVE"}, format="json")
        check("★★ 重复审核同一道 → 409（状态机挡住）",
              r_appr2.status_code == 409,
              f"HTTP {r_appr2.status_code} {code_of(r_appr2)}")

        # 驳回路径：另造一道待审（同一道题不能提交两次，见上面的幂等断言）
        q_src2 = QuestionService.create_question(
            org_id=ORG_ID, course_id=course, question_type="TRUE_FALSE",
            stem_text=f"{TAG}将被驳回的公共题", answer={"value": True},
            check_duplicate=False, created_by_id=submitter.id,
        )
        r_sub2 = c_submitter.post(
            f"/api/v1/questions/{q_src2.id}/submit-to-public/", {}, format="json")
        pub3_id = (data(r_sub2) or {}).get("public_question_id")
        check("★ 第二道待审题已提交", bool(pub3_id), str(data(r_sub2))[:100])

        r_rej = c_admin.post(
            f"/api/v1/questions/public/{pub3_id}/review/",
            {"action": "REJECT", "reason": "题干缺少条件，请补"}, format="json")
        check("★★ 驳回成功 → 200", r_rej.status_code == 200,
              f"HTTP {r_rej.status_code} {code_of(r_rej)}")
        rej_q = Question._base_manager.get(pk=pub3_id)
        check("★★ 状态为 REJECTED", rej_q.status == QuestionStatus.REJECTED)
        check("★★ 驳回理由落库（老师收到的唯一反馈）",
              ((rej_q.source_ref or {}).get("reject_reason") or "") == "题干缺少条件，请补",
              str((rej_q.source_ref or {}).get("reject_reason")))
        check("★★ 被驳回的题外校不可见",
              not Question.objects.for_org(partner.id).filter(pk=pub3_id).exists())

        # 批量：混入一道已通过的
        r_batch = c_admin.post(
            "/api/v1/questions/public/batch-review/",
            {"question_ids": [pub2_id, pub3_id], "action": "APPROVE"},
            format="json")
        bb = data(r_batch) or {}
        check("★★ 批量审核：已审的进 skipped，不是整批失败",
              r_batch.status_code == 200
              and pub2_id not in (bb.get("done") or [])
              and any(int(s["id"]) == pub2_id for s in (bb.get("skipped") or [])),
              f"HTTP {r_batch.status_code} {str(bb)[:120]}")

        r_batch_big = c_admin.post(
            "/api/v1/questions/public/batch-review/",
            {"question_ids": list(range(1, 60)), "action": "APPROVE"},
            format="json")
        check("★ 批量超过 50 道 → 400（减速带）",
              r_batch_big.status_code == 400, f"HTTP {r_batch_big.status_code}")

        r_arch_bad = c_admin.post(
            f"/api/v1/questions/public/{pub3_id}/archive/", {}, format="json")
        check("★ 未通过的题不能下架 → 409",
              r_arch_bad.status_code == 409, f"HTTP {r_arch_bad.status_code}")

        # ══════════════════════════════════════════════════
        print("\n【U15】下载到私有库")
        # ══════════════════════════════════════════════════
        r_dl_bad = c_school.post(
            f"/api/v1/questions/public/{pub2_id}/download/",
            {"course_id": 99999999}, format="json")
        check("★★ 下载必须指定**本机构**的课程（否则 400）",
              r_dl_bad.status_code == 400,
              f"HTTP {r_dl_bad.status_code} {code_of(r_dl_bad)}")

        other_course = Course.objects.for_org(partner.id).first()
        if other_course is not None:
            r_dl_other = c_partner.post(
                f"/api/v1/questions/public/{pub2_id}/download/",
                {"course_id": other_course.id}, format="json")
            check("★ 外校用自己的课程可以下载（双轨闭环）",
                  r_dl_other.status_code in (201, 400, 409),
                  f"HTTP {r_dl_other.status_code}")
            # ★ 批次 B·D6：不传 node_ids 也允许下载，但必须**如实说**
            #   「知识点还没绑」。静默成功才是灾难——老师找不到题为什么不进卷子。
            if r_dl_other.status_code == 201:
                oth = data(r_dl_other) or {}
                check("★ 不带知识点下载 → 回执 needs_knowledge_binding=True",
                      oth.get("needs_knowledge_binding") is True
                      and not (oth.get("mapped_nodes") or []),
                      str({k: oth.get(k) for k in
                           ("mapped_nodes", "needs_knowledge_binding")})[:120])
                check("★ 不带知识点的副本**不进**组卷池（D6 条件 4）",
                      not Question.objects.for_org(partner.id)
                      .usable_for_paper()
                      .filter(pk=oth.get("question_id")).exists())

        r_dl = c_school.post(
            f"/api/v1/questions/public/{pub2_id}/download/",
            {"course_id": course,
             "task_id": node.task_id if node else None,
             "node_ids": [node.id]},
            format="json")
        check("★★ 下载成功 → 201", r_dl.status_code == 201,
              f"HTTP {r_dl.status_code} {code_of(r_dl)} {str(data(r_dl))[:100]}")
        dl = data(r_dl) or {}
        copy_id = dl.get("question_id")
        copy_q = Question._base_manager.filter(pk=copy_id).first() if copy_id else None
        check("★★ 副本是 DRAFT（过了平台审 ≠ 过了本校审）",
              copy_q is not None and copy_q.status == QuestionStatus.DRAFT,
              getattr(copy_q, "status", None))
        check("★★ 副本记了 source_question_id（可追溯）",
              copy_q is not None and copy_q.source_question_id == pub2_id)
        check("★★ 副本记了 source_version（漂移判据）",
              copy_q is not None and bool(copy_q.source_version))
        check("★★ 副本落在本机构课程上（不是来源机构的课程）",
              copy_q is not None and copy_q.course_id == course
              and copy_q.org_id == ORG_ID)
        # ★ 批次 B·D6：知识点必须由下载方显式指定（传 node_ids），
        #   不再按 code 自动映射 —— 一个人一棵树之后按 code 会静默挂错人。
        check("★★ 下载时显式指定的知识点落在副本上（D6：手动绑定）",
              copy_q is not None and copy_q.knowledge_links.filter(
                  knowledge_node=node).exists(),
              f"mapped={dl.get('mapped_nodes')} "
              f"needs={dl.get('needs_knowledge_binding')}")
        check("★★ 回执 mapped_nodes 里带着绑上的节点（前端要回显）",
              any(int(m.get("node_id") or 0) == node.id
                  for m in (dl.get("mapped_nodes") or [])),
              str(dl.get("mapped_nodes"))[:120])
        check("★ 绑定来的知识点标为 IMPORT（待人工确认）",
              copy_q is not None and copy_q.knowledge_links.filter(
                  source="IMPORT").exists())
        check("★★ 回执带来源题的原始知识点编码（只作对照提示，不参与匹配）",
              node.code in (dl.get("source_node_codes") or []),
              str(dl.get("source_node_codes"))[:80])
        check("★★ 下载后仍**不**自动进组卷池（要先本校审）",
              not Question.objects.for_org(ORG_ID).usable_for_paper()
              .filter(pk=copy_id).exists())

        r_dl_dup = c_school.post(
            f"/api/v1/questions/public/{pub2_id}/download/",
            {"course_id": course}, format="json")
        check("★★ 重复下载 → 409（附已有副本 id）",
              r_dl_dup.status_code == 409
              and (raw(r_dl_dup).get("data") or {}).get("existing_question_id") == copy_id,
              f"HTTP {r_dl_dup.status_code} {str(raw(r_dl_dup))[:120]}")

        # 审核通过后可组卷
        QuestionService.approve_question(
            org_id=ORG_ID, question_id=copy_id,
            operator_id=school.id, reason="本校确认适用",
        )
        check("★★ 副本审核通过后才进组卷池",
              Question.objects.for_org(ORG_ID).usable_for_paper()
              .filter(pk=copy_id).exists())

        # 漂移：改公共题 → 副本的 source_drift 应为 True
        r_ss0 = c_school.get(f"/api/v1/questions/{copy_id}/source-status/")
        ss0 = data(r_ss0) or {}
        check("★ source-status 初始不漂移", ss0.get("drifted") is False, str(ss0)[:120])
        pub2.stem_text = pub2.stem_text + "（平台修订）"
        pub2.save(update_fields=["stem_text", "updated_at"])
        r_ss1 = c_school.get(f"/api/v1/questions/{copy_id}/source-status/")
        ss1 = data(r_ss1) or {}
        check("★★ 公共题被修订后 → drifted=True（角标数据源）",
              ss1.get("drifted") is True, str(ss1)[:140])
        r_list = c_school.get(
            f"/api/v1/questions/?keyword={TAG}待提交&page_size=50")
        check("★ 列表里也带漂移标记（不用逐条查来源）",
              any(x.get("source_drift") is True for x in rows_of(r_list)),
              str([(x.get("id"), x.get("source_drift")) for x in rows_of(r_list)][:5]))

        # 下架后不能再下载
        r_arch = c_admin.post(
            f"/api/v1/questions/public/{pub2_id}/archive/",
            {"reason": "内容需重写"}, format="json")
        check("★★ 下架已通过的公共题 → 200", r_arch.status_code == 200,
              f"HTTP {r_arch.status_code} {code_of(r_arch)}")
        check("★★ 下架后外校立刻不可见（ARCHIVED 不在放行集合里）",
              not Question.objects.for_org(partner.id).filter(pk=pub2_id).exists())
        check("★★ 下架**不影响**已下载副本（复制语义的代价）",
              Question.objects.for_org(ORG_ID).private_only()
              .filter(pk=copy_id).exists())

        submitter2 = User.objects.create_user(
            username=f"{TAG}sub2", password="Tmp@12345678", real_name="再下载教师",
            role=Role.TEACHER, org_id=ORG_ID,
        )
        c_sub2 = APIClient()
        c_sub2.force_authenticate(user=submitter2)
        r_dl_arch = c_sub2.post(
            f"/api/v1/questions/public/{pub2_id}/download/",
            {"course_id": course}, format="json")
        check("★★ 下架后新用户无法再下载 → 409",
              r_dl_arch.status_code == 409
              and code_of(r_dl_arch) == "QUESTION_BANK.SOURCE_UNAVAILABLE",
              f"HTTP {r_dl_arch.status_code} {code_of(r_dl_arch)}")

        # ══════════════════════════════════════════════════
        print("\n【B4】带图双轨（配图随题一起走，方案三）")
        # ══════════════════════════════════════════════════
        #
        # ★★ 这一组要拦的是「图在某个环节悄悄没了」：
        #
        #   方案三之前，带图的题**根本提交不了**（默认 409，只能丢图）。
        #   现在它能提交了，于是新的失效形态是「提交成功、但公共题没图」
        #   或「下载成功、但本校副本没图」—— 两者都返回 201/200，
        #   只在老师打开那道题时才发现，而那时他已经找不到原因。
        #
        #   所以每一条都要断到**图本身**：归哪个机构、状态是什么、
        #   挂载点是不是还在、字节是不是同一份。
        #
        # ★ 用内存存储：对象存储里的**字节不随事务回滚**，
        #   用 LocalStorage 会往 `.zf-storage/` 留下真文件（清理清单又长一条）。
        import io as _io

        from PIL import Image as _Image

        from apps.media.models import Asset, AssetKind
        from apps.media.services import MediaService
        from apps.media.storage import MemoryStorage, get_backend, set_backend
        from apps.questionbank.models import (
            FigureAttachPoint,
            FigureConfirmMethod,
            FigureReviewStatus,
            QuestionImage,
        )

        mem = get_backend()
        if not isinstance(mem, MemoryStorage):
            mem = MemoryStorage()
            set_backend(mem)

        def _png(rgb: tuple[int, int, int]) -> bytes:
            buf = _io.BytesIO()
            _Image.new("RGB", (120, 80), rgb).save(buf, format="PNG")
            return buf.getvalue()

        def _attach(q, point: str, seq: int, rgb, confirmed: bool = True):
            a = MediaService.upload_directly(
                org_id=ORG_ID, kind=AssetKind.QUESTION_FIGURE,
                filename="g.png", data=_png(rgb), mime="image/png",
                created_by_id=submitter.id, width=120, height=80,
            )
            img = QuestionService.attach_figure(
                org_id=ORG_ID, question_id=q.id, asset_id=a.id,
                attach_point=point, seq_in_question=seq,
            )
            if confirmed:
                img.confirm(FigureConfirmMethod.CLICK, user=submitter)
            return img

        _fig_opts = [
            {"label": "A", "content_text": "甲", "is_correct": True},
            {"label": "B", "content_text": "乙", "is_correct": False},
            {"label": "C", "content_text": "丙", "is_correct": False},
            {"label": "D", "content_text": "丁", "is_correct": False},
        ]

        q_fig = QuestionService.create_question(
            org_id=ORG_ID, course_id=course, question_type="SINGLE_CHOICE",
            stem_text=f"{TAG}带两张选项图的题", answer={"value": "A"},
            options=_fig_opts, check_duplicate=False,
            created_by_id=submitter.id,
        )
        img_a = _attach(q_fig, FigureAttachPoint.OPTION_A, 1, (200, 30, 30))
        _attach(q_fig, FigureAttachPoint.OPTION_B, 2, (30, 200, 30))
        q_fig.refresh_from_db()
        check("★ 造图就位：2 张已确认的选项图",
              q_fig.figure_count == 2, f"figure_count={q_fig.figure_count}")

        r_fig = c_submitter.post(
            f"/api/v1/questions/{q_fig.id}/submit-to-public/",
            {"note": "带图题"}, format="json")
        check("★★ 带图题提交 → 201（不再是「必须先丢图」）",
              r_fig.status_code == 201,
              f"HTTP {r_fig.status_code} {code_of(r_fig)} {detail_of(r_fig)}")
        fig_body = data(r_fig) or {}
        pub_fig_id = fig_body.get("public_question_id")
        check("★★ 回执如实报「带过去 2 张」",
              fig_body.get("shared_figures") == 2
              and fig_body.get("dropped_figures") == 0,
              str(fig_body)[:160])
        check("★ 提示语不再说「已丢弃配图」",
              "丢弃" not in str(raw(r_fig).get("message") or ""),
              str(raw(r_fig).get("message"))[:100])

        pub_fig = Question._base_manager.filter(pk=pub_fig_id).first() \
            if pub_fig_id else None
        fig_imgs = list(
            QuestionImage.objects.filter(
                question_id=pub_fig_id, deleted_at__isnull=True,
            ).select_related("asset").order_by("seq_in_question")
        ) if pub_fig_id else []
        check("★★ 公共题上有 2 张图（不是「提交成功但没图」）",
              len(fig_imgs) == 2, f"{len(fig_imgs)} 张")
        check("★★ 公共题的图归**平台机构**（不是共享源校那一行）",
              all(i.org_id == pf.id and i.asset.org_id == pf.id for i in fig_imgs),
              str([(i.org_id, i.asset.org_id) for i in fig_imgs]))
        check("★★ 图的 oss_key 在平台命名空间下（源校清理不影响公共库）",
              all(i.asset.oss_key.startswith(f"zf/{pf.id}/") for i in fig_imgs),
              str([i.asset.oss_key for i in fig_imgs])[:160])
        check("★★ 源校那张 asset 没有被搬走（复制而非迁移）",
              Asset.objects.filter(pk=img_a.asset_id, org_id=ORG_ID).exists())
        check("★★ 公共题的图是 CONFIRMED + IMPORT（上游已确认，不必再审一遍）",
              all(i.review_status == FigureReviewStatus.CONFIRMED
                  and i.confirm_method == FigureConfirmMethod.IMPORT
                  for i in fig_imgs),
              str([(i.review_status, i.confirm_method) for i in fig_imgs]))
        check("★★ 确认人不填（本校没人做过这个动作，填名字会指向无关的人）",
              all(i.confirmed_by_id is None for i in fig_imgs))
        check("★★ 引用计数从 0 起算并挂 1 次（沿用源值会让它永远删不掉）",
              all(i.asset.ref_count == 1 for i in fig_imgs),
              str([i.asset.ref_count for i in fig_imgs]))
        check("★★ F3 的挂载点原样保留（丢了就变成「四张图全在题干上」）",
              [i.attach_point for i in fig_imgs]
              == [FigureAttachPoint.OPTION_A, FigureAttachPoint.OPTION_B],
              str([i.attach_point for i in fig_imgs]))
        check("★ 反规范化缓存对齐（列表说有几张就真有几张）",
              pub_fig is not None and pub_fig.figure_count == 2
              and pub_fig.has_figure is True,
              f"{getattr(pub_fig, 'figure_count', None)}")

        # ── 未确认的图：拒，且不留半成品 ──
        q_unconf = QuestionService.create_question(
            org_id=ORG_ID, course_id=course, question_type="SINGLE_CHOICE",
            stem_text=f"{TAG}有未确认配图的题", answer={"value": "A"},
            options=_fig_opts, check_duplicate=False,
            created_by_id=submitter.id,
        )
        _attach(q_unconf, FigureAttachPoint.STEM, 1, (9, 9, 9), confirmed=False)
        n_pub_before = Question.objects.all_orgs().filter(bank_id=pub.id).count()
        r_unconf = c_submitter.post(
            f"/api/v1/questions/{q_unconf.id}/submit-to-public/", {}, format="json")
        check("★★ 有未确认的图 → 409（不能把「配图待定」的题塞进公共库）",
              r_unconf.status_code == 409,
              f"HTTP {r_unconf.status_code} {code_of(r_unconf)}")
        unconf_data = data(r_unconf) or {}
        check("★★ 回执带 unconfirmed_count（前端靠它区别「去确认」与「真丢图」）",
              (unconf_data.get("unconfirmed_count") or 0) == 1,
              str(unconf_data)[:160])
        check("★★ 被拒之后公共库里**没有半成品**",
              Question.objects.all_orgs().filter(bank_id=pub.id).count()
              == n_pub_before)

        # ── drop_figures 仍是逃生门 ──
        q_drop = QuestionService.create_question(
            org_id=ORG_ID, course_id=course, question_type="SINGLE_CHOICE",
            stem_text=f"{TAG}明确不带图提交的题", answer={"value": "A"},
            options=_fig_opts, check_duplicate=False,
            created_by_id=submitter.id,
        )
        _attach(q_drop, FigureAttachPoint.STEM, 1, (50, 50, 200))
        r_drop = c_submitter.post(
            f"/api/v1/questions/{q_drop.id}/submit-to-public/",
            {"drop_figures": True}, format="json")
        drop_body = data(r_drop) or {}
        check("★ drop_figures=true 仍可用（逃生门）",
              r_drop.status_code == 201,
              f"HTTP {r_drop.status_code} {code_of(r_drop)}")
        check("★ 丢弃时如实报数（shared=0 / dropped=1）",
              drop_body.get("shared_figures") == 0
              and drop_body.get("dropped_figures") == 1,
              str(drop_body)[:160])

        # ── 审核队列能看到「带几张图」 ──
        r_q_fig = c_admin.get("/api/v1/questions/public/review-queue/?limit=200")
        q_items = (data(r_q_fig) or {}).get("items") or []
        item_fig = next(
            (x for x in q_items if int(x.get("id") or 0) == int(pub_fig_id or 0)),
            None)
        check("★★ 审核队列项带 shared_figures（审核员要看得见这道题带图）",
              item_fig is not None and item_fig.get("shared_figures") == 2,
              str(item_fig)[:160] if item_fig else "队列里没找到这道题")

        r_appr_fig = c_admin.post(
            f"/api/v1/questions/public/{pub_fig_id}/review/",
            {"action": "APPROVE"}, format="json")
        check("★★ 带图的公共题能通过审核（配图门禁不误伤）",
              r_appr_fig.status_code == 200,
              f"HTTP {r_appr_fig.status_code} {code_of(r_appr_fig)} "
              f"{detail_of(r_appr_fig)}")

        r_dl_fig = c_school.post(
            f"/api/v1/questions/public/{pub_fig_id}/download/",
            {"course_id": course, "node_ids": [node.id]}, format="json")
        check("★★ 带图题下载 → 201", r_dl_fig.status_code == 201,
              f"HTTP {r_dl_fig.status_code} {code_of(r_dl_fig)} "
              f"{detail_of(r_dl_fig)}")
        dl_fig = data(r_dl_fig) or {}
        copy_fig_id = dl_fig.get("question_id")
        check("★★ 回执如实报「复制过来 2 张」",
              dl_fig.get("copied_figures") == 2
              and not (dl_fig.get("missing_figures") or []),
              str({k: dl_fig.get(k) for k in
                   ("copied_figures", "missing_figures", "lost_figures")})[:160])

        copy_imgs = list(
            QuestionImage.objects.filter(
                question_id=copy_fig_id, deleted_at__isnull=True,
            ).select_related("asset").order_by("seq_in_question")
        ) if copy_fig_id else []
        check("★★ 本校副本上有 2 张图",
              len(copy_imgs) == 2, f"{len(copy_imgs)} 张")
        check("★★ 副本的图归**本校**（与公共库那份互相独立）",
              all(i.org_id == ORG_ID and i.asset.org_id == ORG_ID
                  for i in copy_imgs),
              str([(i.org_id, i.asset.org_id) for i in copy_imgs]))
        check("★★ 副本的图与公共库的图是两行 asset（不是共享指针）",
              {i.asset_id for i in copy_imgs}.isdisjoint(
                  {i.asset_id for i in fig_imgs}),
              "asset_id 有交集")
        check("★★ 副本的图是 CONFIRMED + IMPORT（下载来就能用）",
              all(i.review_status == FigureReviewStatus.CONFIRMED
                  and i.confirm_method == FigureConfirmMethod.IMPORT
                  for i in copy_imgs),
              str([(i.review_status, i.confirm_method) for i in copy_imgs]))
        check("★★ 字节是同一份（读回来比对，不是只看元数据）",
              len(copy_imgs) == 2 and all(
                  mem.get(c.asset.oss_key)
                  == mem.get(p.asset.oss_key)
                  for c, p in zip(copy_imgs, fig_imgs)
              ), "字节不一致")
        check("★★ 挂载点一起过来（F3 的四个选项才点得到图）",
              [i.attach_point for i in copy_imgs]
              == [FigureAttachPoint.OPTION_A, FigureAttachPoint.OPTION_B],
              str([i.attach_point for i in copy_imgs]))

        # ★★ 方案三存在的唯一理由：下载来就能用
        QuestionService.approve_question(
            org_id=ORG_ID, question_id=copy_fig_id,
            operator_id=school.id, reason="带图副本，本校确认适用",
        )
        check("★★ 带图副本能过本校审核（图不需要再逐张确认）",
              Question._base_manager.get(pk=copy_fig_id).status
              == QuestionStatus.APPROVED)
        check("★★ 且直接进得了组卷池",
              Question.objects.for_org(ORG_ID).usable_for_paper()
              .filter(pk=copy_fig_id).exists())

        # ══════════════════════════════════════════════════
        print("\n【B5】公共题配图『看得见』（跨机构只开这一个口子）")
        # ══════════════════════════════════════════════════
        #
        # ★★ 这一组守的是「为了看得见，别把媒体授权整个放开」：
        #
        #   公共题的图归**平台机构**，外校走老端点必然 404，于是详情页
        #   只能显示 `asset #12` 这行字 —— 老师要决定「要不要下载这道
        #   公共题」，却看不到图上画的是什么。这是公共库真正卡住的地方。
        #
        #   放开的正确做法是**新开一条白名单**，不是放宽 `for_org()`：
        #     · 只放 `kind=QUESTION_FIGURE`
        #     · 只放「随已审公共题的已确认图」
        #     · 老端点一行不改
        #
        #   所以每条正向断言都要配一条**反向断言**：老端点仍是 404、
        #   私有题的图仍然读不到、扫描原图仍然读不到。
        pub_asset_id = fig_imgs[0].asset_id if fig_imgs else None
        PUB_URL = "/api/v1/media/public-figures/{}/content/"
        ORG_URL = "/api/v1/media/assets/{}/content/"

        r_pub_read = c_partner.get(PUB_URL.format(pub_asset_id))
        check("★★ 外校能取到公共题配图 → 200（这道题现在真的看得见了）",
              r_pub_read.status_code == 200,
              f"HTTP {r_pub_read.status_code} {code_of(r_pub_read)}")
        check("★★ 字节与公共库那份完全一致（不是占位图/空响应）",
              r_pub_read.status_code == 200
              and r_pub_read.content == mem.get(fig_imgs[0].asset.oss_key),
              f"{len(getattr(r_pub_read, 'content', b''))} 字节")
        check("★★ 老端点对外校仍是 404（没有顺手把 for_org 放宽）",
              c_partner.get(ORG_URL.format(pub_asset_id)).status_code == 404)
        check("★ 本校读公共题的图也走同一条白名单（不按 viewer 机构分叉）",
              c_submitter.get(PUB_URL.format(pub_asset_id)).status_code == 200)

        # ── 反向：私有题的图不能因为「开了个新端点」被外校读到 ──
        q_priv_fig = QuestionService.create_question(
            org_id=ORG_ID, course_id=course, question_type="SINGLE_CHOICE",
            stem_text=f"{TAG}私有题的图不该外泄", answer={"value": "A"},
            options=_fig_opts, check_duplicate=False,
            created_by_id=submitter.id,
        )
        priv_img = _attach(q_priv_fig, FigureAttachPoint.STEM, 1, (7, 7, 7))
        check("★★ 私有题的图：外校走白名单端点 → 404（机构隔离仍在）",
              c_partner.get(PUB_URL.format(priv_img.asset_id)).status_code == 404)

        # ── 详情里的 content_url 必须指向对的端点 ──
        # ★ 先做这一步再挂 SCAN_RAW：那一步会把脏图挂到公共题上，
        #   而脏图**本来就不该**出现在白名单里（content_url 会退回
        #   本机构端点）—— 那会让这里的断言变成「测了个中间态」。
        r_pub_detail = c_partner.get(f"/api/v1/questions/{pub_fig_id}/")
        pub_figs = ((data(r_pub_detail) or {}).get("figures") or [])
        check("★★ 公共题详情的 content_url 走白名单端点",
              r_pub_detail.status_code == 200 and pub_figs
              and all(str(f.get("content_url") or "").startswith(
                  "/api/v1/media/public-figures/") for f in pub_figs),
              str([f.get("content_url") for f in pub_figs])[:160])

        r_priv_detail = c_school.get(f"/api/v1/questions/{q_priv_fig.id}/")
        priv_figs = ((data(r_priv_detail) or {}).get("figures") or [])
        check("★★ 私有题详情的 content_url 仍走本机构端点",
              r_priv_detail.status_code == 200 and priv_figs
              and all(str(f.get("content_url") or "").startswith(
                  "/api/v1/media/assets/") for f in priv_figs),
              str([f.get("content_url") for f in priv_figs])[:160])
        check("★★ 两个端点前缀不同（同一 asset_id 在两张表里是两个文件）",
              bool(pub_figs) and bool(priv_figs)
              and pub_figs[0]["content_url"] != priv_figs[0]["content_url"])

        # ── 反向：扫描原图即使被公共题引用也不能读 ──
        # ★ 只判「有没有公共题引用」是不够的：整页扫描图里有别人的
        #   答卷、姓名、学号。必须连 `kind` 一起判。
        raw_img = _attach(q_priv_fig, FigureAttachPoint.STEM, 2, (8, 8, 8))
        Asset.objects.filter(pk=raw_img.asset_id).update(
            kind=AssetKind.SCAN_RAW)
        QuestionImage.objects.filter(pk=raw_img.pk).update(
            question_id=pub_fig_id, org_id=pf.id,
            review_status=FigureReviewStatus.CONFIRMED,
        )
        check("★★ kind=SCAN_RAW 即使被已审公共题引用 → 仍 404（整页原图不外泄）",
              c_partner.get(PUB_URL.format(raw_img.asset_id)).status_code == 404)

        transaction.set_rollback(True)

    print("\n" + "=" * 74)
    print(f"  通过 {PASS} / 失败 {FAIL}")
    print("=" * 74)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
