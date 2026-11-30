"""知识库条目 **归属与写权限** 回归（2026-10-23 需求方拍板：条目归老师个人）。

★★ 口径（照此实现，不自行发明）：

    > 知识点条目归属属于老师，由老师自行建立。

    落实成四条可证伪的规则：

      ① **写归个人**：教师只能改/删/归档 `created_by == 自己` 的条目；
         学校平台账户可管全机构；`created_by IS NULL`（学校统一导入）
         的公共条目只有学校平台账户能动。
      ② **读仍共享**：列表不按人收窄 —— 条目是全校 AI 生题的共同依据
         （`ai_call_log.kb_entry_ids` 按机构记），按人隔离会让
         「AI 引用了打不开的条目」与 L1 门禁计数互相矛盾。
      ③ **D7 版本快照**：有题不再拦写；自己建的条目可编辑，编辑生成
         不可变新版本，老题仍锁定旧版本，依据不漂移。
      ④ **列表必须自证**：接口回传 `editable` / `blocking_nodes` / `owner`，
         其中 `editable` 只看归属，`blocking_nodes` 退为统计展示，
         不得再把「被 N 题引用」说成不能改。

★★ 本脚本跑在**真库 PostgreSQL**（机构 1：44 个知识点 / 110 条条目 /
    1944 道在用题）。所有构造数据按**本次创建的精确 id**清理，
    `finally` 里当场断言计数回到脚本启动基线 —— **不按名字前缀清**。

运行::

    python scripts/verify_knowledge_entry_owner.py

★ **只跑 PG**。理由不是偷懒：本脚本要断言「blocking 与真实题数一致」，
  依赖机构 1 的真实题目关联；而 `.devdeps` 里那份 sqlite 壳库是
  迁移自检用的旧快照（连 `classroom.owner_id` 列都没有），
  在它上面跑出来的「通过」没有意义 —— 那不是回归，是自欺。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
# ★ 必须显式给 PORT：settings 默认 5432，那是**别的项目**的库，
#   少了它就会连错库并报「密码错误」（误导性极强）。
os.environ["ZF_DB_HOST"] = "127.0.0.1"
os.environ["ZF_DB_PORT"] = "15433"
os.environ["ZF_DB_NAME"] = "zhifou"
os.environ["ZF_DB_USER"] = "zhifou"
os.environ["ZF_DB_PASSWORD"] = "zhifou"

ENGINE = "pg"
for i, a in enumerate(sys.argv):
    if a == "--engine" and i + 1 < len(sys.argv):
        ENGINE = sys.argv[i + 1]
if ENGINE == "sqlite":
    # ★ 显式拒绝，而不是「跑一半崩在缺列上」：崩在 SQL 层看起来像
    #   脚本写错了，会诱导人去改脚本而不是换库。
    print("★ 本脚本只跑 PostgreSQL：需要机构 1 的真实题目关联。"
          "（sqlite 壳库是迁移自检用的旧快照，跑它没有意义）")
    sys.exit(2)
os.environ.pop("ZF_DB_ENGINE", None)

try:                                  # 控制台是 GBK
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.core.cache import cache  # noqa: E402
from django.db import connection  # noqa: E402
from django.test.utils import CaptureQueriesContext  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.accounts.services import AuthService  # noqa: E402
from apps.audit.models import AuditLog  # noqa: E402
from apps.knowledge.models import (  # noqa: E402
    Chapter,
    Course,
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeEntryVersion,
    KnowledgeNode,
    Task,
)
from apps.knowledge.services import KnowledgeEntryService  # noqa: E402
from apps.org.models import Org  # noqa: E402
from apps.questionbank.models import (  # noqa: E402
    KnowledgeLinkSource,
    Question,
    QuestionKnowledge,
)

ORG = 1
KN = "/api/v1/knowledge"

# ★ 再核一次**实际**数据库：`ZF_DB_ENGINE` 被外部设成空串时，
#   `os.environ.pop` 与 `setdefault` 都挡不住（它判的是键存在）。
#   直接问 Django 自己 —— 与本项目 `verify_media_services.py` 同一道闸。
if connection.vendor != "postgresql":
    print(f"★ 实际数据库是 {connection.vendor}，本脚本只接受 postgresql。")
    sys.exit(2)

#: 本次构造的账号（★ 精确名，不用前缀通配）
U_ADMIN = "zfo_admin_probe"
U_ALICE = "zfo_alice_probe"
U_BOB = "zfo_bob_probe"
U_STU = "zfo_stu_probe"
TEST_USERS = (U_ADMIN, U_ALICE, U_BOB, U_STU)
PW = "OwnerProbe123"

#: 本次构造的条目标题前缀（清理时按**精确标题**认领，仍不用通配）
MARK = "[归属回归]"

#: ★ 自建私有课程（2026-11-23，一人一棵树之后）：写链路必须有**自己的课**，
#:   否则 `can_write_course()` 一律 403「该课程在公共课程库中」。
TEST_COURSE_CODE = "ZFO-OWN"

PASS = 0
FAIL = 0
FAILED: list[str] = [
]

#: 我创建的东西，逐 id 跟踪
MINE: dict[str, set[int]] = {
    "entry": set(), "link": set(), "user": set(), "audit": set(),
    "node": set(), "course": set(), "chapter": set(), "task": set(),
    "question": set(), "qlink": set(),
}


def check(name: str, ok: bool, detail: str = "") -> bool:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        FAILED.append(f"{name} —— {detail}")
        print(f"  ✗ {name}   {detail}")
    return ok


def section(title: str) -> None:
    print(f"\n== {title} ==")


def body(r):
    try:
        return r.json()
    except Exception:  # noqa: BLE001
        return {}


def api(path: str) -> str:
    return f"{KN}{path}"


# ══════════════════════════════════════════════════════════════
#  基线 / 残留 / 清理
# ══════════════════════════════════════════════════════════════


def counts() -> dict[str, int]:
    return {
        "knowledge_entry": KnowledgeEntry._base_manager.count(),
        "entry_node": KnowledgeEntryNode._base_manager.count(),
        "knowledge_node": KnowledgeNode._base_manager.count(),
        "knowledge_course": Course._base_manager.count(),
        "knowledge_chapter": Chapter._base_manager.count(),
        "knowledge_task": Task._base_manager.count(),
        "question": Question._base_manager.count(),
        "question_knowledge": QuestionKnowledge._base_manager.count(),
        "user": User._base_manager.count(),
        "audit_log": AuditLog.objects.count(),
    }


def adopt_residue() -> int:
    """认领并清掉上一轮崩溃留下的本脚本残留（**按精确标识**）。

    ★ 先认领再取基线：顺序反了基线会含残留 → 断言虚高 → 脏库也全绿。
    """
    users = list(User._base_manager.filter(username__in=TEST_USERS))
    entries = list(
        KnowledgeEntry._base_manager.filter(title__startswith=MARK)
    )
    entry_ids = sorted({e.id for e in entries})
    courses = list(Course._base_manager.filter(code=TEST_COURSE_CODE))
    course_ids = [c.id for c in courses]
    nodes = list(KnowledgeNode._base_manager.filter(
        course_id__in=course_ids).values_list("id", flat=True))
    questions = list(Question._base_manager.filter(
        stem_text__startswith="归属回归").values_list("id", flat=True))
    if not users and not entry_ids and not course_ids:
        return 0
    print(f"★ 发现上一轮残留：entry={entry_ids} "
          f"user={[u.username for u in users]}")
    KnowledgeEntryNode._base_manager.filter(entry_id__in=entry_ids).delete()
    KnowledgeEntry._base_manager.filter(id__in=entry_ids).delete()
    QuestionKnowledge._base_manager.filter(
        knowledge_node_id__in=nodes).delete()
    Question._base_manager.filter(id__in=questions).delete()
    KnowledgeNode._base_manager.filter(course_id__in=course_ids).delete()
    Task._base_manager.filter(course_id__in=course_ids).delete()
    Chapter._base_manager.filter(course_id__in=course_ids).delete()
    Course._base_manager.filter(id__in=course_ids).delete()
    User._base_manager.filter(id__in=[u.id for u in users]).delete()
    return len(users) + len(entry_ids) + len(course_ids)


def cleanup(audit_floor: int) -> None:
    """按**跟踪到的 id** 清，最后兜底清掉本轮新增的审计行。"""
    KnowledgeEntryNode._base_manager.filter(
        id__in=MINE["link"]).delete()
    KnowledgeEntry._base_manager.filter(
        id__in=MINE["entry"]).delete()
    # ★ 自建课程树反序删（外键 PROTECT，顺序反了会在 finally 里抛）
    QuestionKnowledge._base_manager.filter(
        id__in=MINE["qlink"]).delete()
    Question._base_manager.filter(id__in=MINE["question"]).delete()
    KnowledgeNode._base_manager.filter(id__in=MINE["node"]).delete()
    Task._base_manager.filter(id__in=MINE["task"]).delete()
    Chapter._base_manager.filter(id__in=MINE["chapter"]).delete()
    Course._base_manager.filter(id__in=MINE["course"]).delete()
    User._base_manager.filter(id__in=MINE["user"]).delete()
    # ★ 兜底：登录与写操作都会写审计。逐个跟踪不可靠，
    #   用「基线最大 id 之上」一刀切（与 crud 脚本同一做法）。
    AuditLog.objects.filter(id__gt=audit_floor).delete()


def max_audit_id() -> int:
    return AuditLog.objects.order_by("-id").values_list("id", flat=True).first() or 0


# ══════════════════════════════════════════════════════════════
#  数据准备
# ══════════════════════════════════════════════════════════════


def mk_user(uname: str, role: str, real: str) -> User:
    u = User.objects.create(
        username=uname, real_name=real, role=role, org_id=ORG, is_active=True)
    u.set_password(PW)
    u.save()
    MINE["user"].add(u.id)
    return u


def login(username: str) -> str:
    return AuthService.login(username=username, password=PW)["access_token"]


def client(token: str) -> APIClient:
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return c


def create_entry(c: APIClient, *, node_id: int, tag: str,
                 content: str | None = None) -> dict:
    """用**真实 HTTP 接口**建条目（顺带验证创建路径仍工作）。"""
    r = c.post(api("/entries/"), {
        "title": f"{MARK}{tag}",
        "content": content or f"{MARK}{tag} 内容",
        "node_ids": [node_id],
        "entry_type": "CONCEPT",
        "source_type": "TEACHER_INPUT",
    }, format="json")
    d = body(r).get("data") or {}
    if d.get("id"):
        MINE["entry"].add(d["id"])
        for link in KnowledgeEntryNode._base_manager.filter(entry_id=d["id"]):
            MINE["link"].add(link.id)
    return {"status": r.status_code, "data": d, "body": body(r)}


def _mk_own_tree(owner: User) -> tuple[KnowledgeNode, KnowledgeNode]:
    """给 `owner` 建一门**自己的**课程树，返回 `(无题节点, 有题节点)`。

    ★ 为什么必须自建（2026-11-23，一人一棵树之后）：
      `can_write_course()` = `course.created_by_id == user.pk`，
      **没有第二个例外**。脚本原来往库里既有节点（挂在公共课程
      `机械基础` 上）建条目，第一条 POST 就 403
      「该课程在公共课程库中，只能挂载到自己的课程」——接口是对的，
      错的是夹具。

    ★ 有题节点必须自己造题挂上去，而不是借库里既有的「有题节点」：
      既有节点同样在公共课程树上，写操作一样会被挡，
      而 E 段要验的是 **D7 版本快照**（有题仍可改），不是课程归属。
    """
    course = Course.objects.create(
        org_id=ORG, name="归属回归-自建课程", code=TEST_COURSE_CODE,
        created_by_id=owner.pk)
    MINE["course"].add(course.id)
    chapter = Chapter.objects.create(
        course=course, name="归属回归章", subject="专业课", seq=1)
    MINE["chapter"].add(chapter.id)
    task = Task.objects.create(
        course=course, chapter=chapter, name="归属回归任务",
        code="ZFO-OWN-T", seq=1)
    MINE["task"].add(task.id)

    def mk_node(code: str, name: str) -> KnowledgeNode:
        n = KnowledgeNode.objects.create(
            org_id=ORG, course=course, task=task, subject="专业课",
            name=name, code=code, level=4, status="ACTIVE", sort_order=900)
        MINE["node"].add(n.id)
        return n

    free = mk_node("ZFO-FREE", "归属回归-无题点")
    busy = mk_node("ZFO-BUSY", "归属回归-有题点")
    q = Question.objects.create(
        org_id=ORG, course=course, task=task, subject="专业课",
        type="TRUE_FALSE", stem_text="归属回归：占位题",
        # ★ 题必须有主人（V-189）：原来写 `created_by=u`，而 `u`
        #   在这个作用域根本不存在（NameError）。用本脚本已建的教师甲。
        created_by=User.objects.get(username=U_ALICE),
        stem_html="<p>归属回归 占位题</p>", answer="T", status="ACTIVE")
    MINE["question"].add(q.id)
    link = QuestionKnowledge.objects.create(
        org_id=ORG, question=q, knowledge_node=busy,
        is_primary=True, weight=1, source=KnowledgeLinkSource.TEACHER)
    MINE["qlink"].add(link.id)
    return free, busy


def pick_nodes() -> tuple[int, int]:
    has_q = set(
        QuestionKnowledge.objects.for_org(ORG)
        .filter(question__deleted_at__isnull=True)
        .values_list("knowledge_node_id", flat=True)
    )
    # ★ A5/A7 要验的是「有题知识点上的条目」，所以这个节点还必须**有条目**。
    #   原来只按「有题」挑（`next(n for n in nodes if n in has_q)`），
    #   挑中的那个节点下一条条目都没有 → 列表返回空 → A5 因 `{}` 红，
    #   而 A6 的 `all(...)` 在空列表上**真空通过** —— 一个红一个假绿，
    #   看起来像「blocking_nodes 没带题数」。
    from apps.knowledge.models import KnowledgeEntryNode

    has_entry = set(
        # ★ 字段名是 `node_id`（不是 `knowledge_node_id`）：
        #   本表的 FK 是 `node`，`_id` 后缀拼出来就是 `node_id`。
        KnowledgeEntryNode.objects.for_org(ORG)
        .values_list("node_id", flat=True)
    )
    nodes = list(KnowledgeNode.objects.order_by("id").values_list("id", flat=True))
    with_q = next((n for n in nodes if n in has_q and n in has_entry), None)
    without_q = next((n for n in nodes if n not in has_q), None)
    return with_q, without_q


# ══════════════════════════════════════════════════════════════
#  断言主体
# ══════════════════════════════════════════════════════════════


def _run(base: dict[str, int]) -> int:
    cache.clear()

    node_q, node_free = pick_nodes()
    if not node_q or not node_free:
        print("★ 找不到「有题 / 无题」两类知识点，无法验证")
        return 2
    print(f"   有题知识点 = {node_q}，无题知识点 = {node_free}")

    mk_user(U_ADMIN, "ORG_ADMIN", "回归管理员")
    mk_user(U_ALICE, "TEACHER", "回归教师甲")
    mk_user(U_BOB, "TEACHER", "回归教师乙")
    mk_user(U_STU, "STUDENT", "回归学生")

    ca = client(login(U_ADMIN))
    calice = client(login(U_ALICE))
    cbob = client(login(U_BOB))
    cstu = client(login(U_STU))

    # ══════════════════════════════════════════════════════════
    section("A · 列表自证：owner / editable / blocking_nodes")
    # ══════════════════════════════════════════════════════════
    r = ca.get(api(f"/entries/?node_id={node_free}"))
    items = (body(r).get("data") or {}).get("items") or []
    check("A1 学校账户可读无题知识点的条目", r.status_code == 200 and bool(items),
          f"HTTP {r.status_code} / {len(items)} 条")
    pub = items[0] if items else {}
    # ★★ A2/A3 口径变更（2026-11-23）：
    #   旧断言是「存量条目 owner 为 null（学校统一导入），学校账户 editable=True」。
    #   两点都已不成立，且都是**产品口径的变化**，不是回归：
    #     · 导入链路改成 `created_by_id=operator_id`
    #       （`import_service` 里 `create_entry(..., created_by_id=operator_id)`），
    #       库里已经**没有** `created_by IS NULL` 的条目了 —— 公共条目是历史形态；
    #     · 写判据同时收紧成「只有创建者本人」
    #       （`assert_entry_writable`：`scope == ORG_ALL` 不再放行），
    #       所以学校账户对**别人的**条目 `editable=False`。
    #   现在验的是这两条**现行**口径，比原来更严：
    #     每条都带 owner（不再有「无主」条目混在列表里）；
    #     学校账户对非本人条目一律 editable=False。
    check("A2 列表每条都带 owner（导入也带 created_by，不再有无主条目）",
          bool(items) and all(i.get("owner") is not None for i in items),
          str([i.get("owner") for i in items[:3]]))
    check("A3 学校账户对**别人的**条目 editable=False（D1 定稿：只读）",
          bool(pub) and pub.get("owner") is not None
          and pub.get("editable") is False, str(pub.get("editable")))
    check("A4 无题知识点 blocking_nodes 为空",
          pub.get("blocking_nodes") == [], str(pub.get("blocking_nodes")))

    r = ca.get(api(f"/entries/?node_id={node_q}"))
    items_q = (body(r).get("data") or {}).get("items") or []
    b0 = (items_q[0].get("blocking_nodes") or [{}])[0] if items_q else {}
    check("A5 有题知识点：blocking_nodes 带编码与题数",
          bool(b0.get("code")) and (b0.get("question_count") or 0) > 0,
          str(b0))
    check("A6 有题知识点：blocking_nodes 只作展示，editable 仍只看归属",
          all(i.get("editable") is False for i in items_q),
          str([i.get("editable") for i in items_q]))

    # 与库对账：question_count 必须等于**同口径**的真实关联题数
    #   ★ 口径必须与 `blocking_by_node` 完全一致（本机构 + 未软删），
    #     否则会出现「接口 0 题、库 151 题」这种假红 ——
    #     差异来自我漏了 for_org，不来自代码。
    real_cnt = (
        QuestionKnowledge.objects.for_org(ORG)
        .filter(knowledge_node_id=node_q, question__deleted_at__isnull=True)
        .values("question_id").distinct().count()
    )
    check("A7 blocking_nodes.question_count 与库内真实题数一致",
          b0.get("question_count") == real_cnt,
          f"接口 {b0.get('question_count')} vs 库 {real_cnt}")

    # ══════════════════════════════════════════════════════════
    section("B · 教师自建 → 自己的条目可改可归档可删")
    # ══════════════════════════════════════════════════════════
    # ★★ 从 B 段起一律用**教师自己的课程树**（2026-11-23）：
    #   `can_write_course()` 只认课程创建者 —— 往公共课程的节点上建条目
    #   必然 403「该课程在公共课程库中」。A 段是纯读断言，仍用库里既有数据；
    #   这里把 `node_free` / `node_q` 两个名字**重新绑定**到自建节点，
    #   于是 B、E、F、H、I 全部落到 alice 自己的课程上。
    #
    # ★ C 段（乙能看到甲的条目）不能跟着切到私有树：
    #   `can_read_course()` 对**私有课**只放行创建者，同事根本读不到 ——
    #   那是「一人一棵树」的必然结果，不是 bug。要验「读仍共享」，
    #   必须用**公共课程**上的条目（全体可读），所以 C 段单独处理。
    public_node = node_free          # A 段用的公共课程节点，C 段继续用它
    alice = User.objects.get(username=U_ALICE)
    _own_free, _own_busy = _mk_own_tree(alice)
    # ★ 后面全部按 **id** 用（拼 URL / 比对），别把模型对象传下去：
    #   f-string 会把节点 `str()` 成名字，拼出来的 URL 直接 400，
    #   而报错看起来像「接口坏了」。
    node_free, node_q = _own_free.id, _own_busy.id
    print(f"   自建课程树：无题点 {node_free} / 有题点 {node_q}")

    made = create_entry(calice, node_id=node_free, tag="甲无题")
    check("B1 教师 POST 建条目 → 201", made["status"] == 201,
          f"HTTP {made['status']} {made['body'].get('code')}")
    eid = made["data"].get("id")
    check("B2 响应 owner 指向创建者本人",
          (made["data"].get("owner") or {}).get("id") ==
          User.objects.get(username=U_ALICE).id,
          str(made["data"].get("owner")))
    check("B3 响应 editable=True（本人 + 无题知识点）",
          made["data"].get("editable") is True,
          str(made["data"].get("editable")))
    check("B4 归属真的落库（created_by = 教师）",
          KnowledgeEntry._base_manager.filter(
              pk=eid, created_by__username=U_ALICE).exists())

    r = calice.patch(api(f"/entries/{eid}/"),
                     {"title": f"{MARK}甲改过"}, format="json")
    check("B5 教师 PATCH 自己的条目 → 200", r.status_code == 200,
          f"HTTP {r.status_code} {body(r).get('code')}")
    check("B6 标题真的改了",
          KnowledgeEntry._base_manager.filter(
              pk=eid, title=f"{MARK}甲改过").exists())

    r = calice.post(api(f"/entries/{eid}/archive/"))
    check("B7 教师归档自己的条目 → 200", r.status_code == 200,
          f"HTTP {r.status_code} {body(r).get('code')}")
    check("B8 归档只改 status，行没软删",
          KnowledgeEntry._base_manager.filter(
              pk=eid, status="ARCHIVED", deleted_at__isnull=True).exists())

    r = calice.delete(api(f"/entries/{eid}/"))
    check("B9 教师 DELETE 自己的条目 → 200", r.status_code == 200,
          f"HTTP {r.status_code} {body(r).get('code')}")
    check("B10 是软删（行仍在，deleted_at 非空）",
          KnowledgeEntry._base_manager.filter(
              pk=eid, deleted_at__isnull=False).exists())

    first_deleted = KnowledgeEntry._base_manager.get(pk=eid).deleted_at
    r = calice.delete(api(f"/entries/{eid}/"))
    same = KnowledgeEntry._base_manager.get(pk=eid).deleted_at
    check("B11 重复 DELETE 幂等（200 且 deleted_at 不变）",
          r.status_code == 200 and same == first_deleted,
          f"HTTP {r.status_code}")

    # ══════════════════════════════════════════════════════════
    section("C · 别人的条目：能看不能改")
    # ══════════════════════════════════════════════════════════
    made2 = create_entry(calice, node_id=node_free, tag="甲第二篇")
    eid2 = made2["data"].get("id")

    # ★★ C 段的「读共享」必须在**公共课程**上验（2026-11-23）：
    #   `can_read_course()` 对私有课只放行创建者 —— 乙读不到甲的私有树，
    #   这是「一人一棵树」的必然结果。而公共课程人人可读，
    #   正是「条目读共享」这条规则仍然成立的地方。
    #   条目的创建者用**平台管理员**（user 1）：他是公共课程的创建者，
    #   也是这条公共树上的既有归属人；乙对他人的条目应当「看得见、改不动」。
    eid_shared = KnowledgeEntryService.create_entry(
        org_id=ORG, content=f"{MARK}公共树上的一条 内容",
        node_ids=[public_node], title=f"{MARK}公共树上的一条",
        created_by_id=1,
    ).id
    MINE["entry"].add(eid_shared)
    for link in KnowledgeEntryNode._base_manager.filter(entry_id=eid_shared):
        MINE["link"].add(link.id)

    r = cbob.get(api(f"/entries/?node_id={public_node}"))
    items_b = (body(r).get("data") or {}).get("items") or []
    row = next((i for i in items_b if i.get("id") == eid_shared), None)
    check("C1 教师乙**能看到**公共课程树上别人的条目（读共享）",
          row is not None, f"items={[i.get('id') for i in items_b][:8]}")
    check("C2 教师乙看到该条 editable=False",
          row is not None and row.get("editable") is False,
          str(row and row.get("editable")))
    check("C3 教师乙看到 owner 是真正的创建者（平台管理员）",
          row is not None and (row.get("owner") or {}).get("id") == 1,
          str(row and row.get("owner")))

    r = cbob.patch(api(f"/entries/{eid_shared}/"), {"title": "乙想改"},
                   format="json")
    check("C4 教师乙 PATCH 他人条目 → 403", r.status_code == 403,
          f"HTTP {r.status_code}")
    check("C5 403 带 data.owner=OTHER（界面能区分「别人的」）",
          (body(r).get("data") or {}).get("owner") == "OTHER",
          str(body(r).get("data")))

    r = cbob.delete(api(f"/entries/{eid_shared}/"))
    check("C6 教师乙 DELETE 他人条目 → 403", r.status_code == 403,
          f"HTTP {r.status_code}")

    r = cbob.post(api(f"/entries/{eid_shared}/archive/"))
    check("C7 教师乙归档他人条目 → 403", r.status_code == 403,
          f"HTTP {r.status_code}")

    check("C8 三次越权都没改动库",
          KnowledgeEntry._base_manager.filter(
              pk=eid_shared, title=f"{MARK}公共树上的一条",
              status="ACTIVE", deleted_at__isnull=True).exists())

    # ══════════════════════════════════════════════════════════
    section("D · 公共条目（created_by 为空）：谁都改不了（含学校账户）")
    # ══════════════════════════════════════════════════════════
    # ★★ 口径两处变更（2026-11-23），两条都是**收紧**，不是回归：
    #   ① 库里已经**没有** `created_by IS NULL` 的存量条目 —— 导入链路
    #      改成 `created_by_id=operator_id`（见 `import_service`）。
    #      所以公共条目由**本脚本造**，用它证明那条历史分支仍然把门：
    #      它一旦被放开，任何人都能改全校 AI 生题的依据。
    #   ② 学校账户**也改不了**公共条目（旧断言 D6 期望 200）。
    #      `assert_entry_writable()` 里 `owner_id is None` 直接拒，
    #      没有 scope 例外 —— 与「D1：管理员只读」一致。
    legacy = KnowledgeEntryService.create_entry(
        org_id=ORG, content=f"{MARK}公共条目 内容",
        node_ids=[node_free], title=f"{MARK}公共条目",
        created_by_id=None,        # ★ 故意留空 = 历史「学校统一导入」形态
    )
    MINE["entry"].add(legacy.id)
    for link in KnowledgeEntryNode._base_manager.filter(entry_id=legacy.id):
        MINE["link"].add(link.id)
    pid = legacy.id

    r = calice.get(api(f"/entries/?node_id={node_free}"))
    pub_row = next(
        (i for i in ((body(r).get("data") or {}).get("items") or [])
         if i.get("id") == pid), None)
    check("D1 教师列表里能看到这条公共条目，且 owner 为 null",
          pub_row is not None and pub_row.get("owner") is None,
          str(pub_row and pub_row.get("owner")))
    check("D2 公共条目对教师 editable=False",
          pub_row is not None and pub_row.get("editable") is False,
          str(pub_row and pub_row.get("editable")))

    r = calice.patch(api(f"/entries/{pid}/"), {"title": "教师想改公共"}, format="json")
    check("D3 教师 PATCH 公共条目 → 403", r.status_code == 403,
          f"HTTP {r.status_code}")
    check("D4 403 带 data.owner=PUBLIC",
          (body(r).get("data") or {}).get("owner") == "PUBLIC",
          str(body(r).get("data")))
    check("D5 提示文案能照做（给出「复制到自己的知识点」这条出路）",
          "复制一份到自己的知识点" in (body(r).get("message") or ""),
          body(r).get("message") or "")

    r = ca.patch(api(f"/entries/{pid}/"), {"title": f"{MARK}学校改的"},
                 format="json")
    check("D6 学校账户 PATCH 公共条目 → 403（旧口径是 200，D1 定稿后收紧）",
          r.status_code == 403,
          f"HTTP {r.status_code} {body(r).get('code')}")
    check("D7 被拒后标题没变",
          KnowledgeEntry._base_manager.filter(
              pk=pid, title=f"{MARK}公共条目").exists())

    r = ca.patch(api(f"/entries/{eid2}/"), {"title": "学校想代管"}, format="json")
    check("D8 学校账户改教师创建的条目 → 403（管理员只读，不是「代管」）",
          r.status_code == 403,
          f"HTTP {r.status_code} {body(r).get('code')}")
    check("D9 403 带 data.owner=OTHER",
          (body(r).get("data") or {}).get("owner") == "OTHER",
          str(body(r).get("data")))

    # ══════════════════════════════════════════════════════════
    section("E · D7 版本快照（归属放行 + 有题不再拦写）")
    # ══════════════════════════════════════════════════════════
    made3 = create_entry(calice, node_id=node_q, tag="甲有题")
    eid3 = made3["data"].get("id")
    check("E1 有题知识点上也能建条目（创建不过闸）",
          made3["status"] == 201, f"HTTP {made3['status']}")
    check("E2 自己建的条目 editable=True（blocking 只展示）",
          made3["data"].get("editable") is True,
          str(made3["data"].get("editable")))

    r = calice.patch(api(f"/entries/{eid3}/"), {"title": "D7 改后标题"},
                     format="json")
    check("E3 教师改自己条目（有题）→ 200", r.status_code == 200,
          f"HTTP {r.status_code} {body(r).get('code')}")
    check("E4 新版本快照已生成（v1 + v2）",
          KnowledgeEntryVersion.objects.filter(
              entry_id=eid3, version_no__in=[1, 2]).count() == 2,
          str(list(KnowledgeEntryVersion.objects.filter(
              entry_id=eid3).values_list("version_no", flat=True))))

    # ══════════════════════════════════════════════════════════
    section("F · 其它身份")
    # ══════════════════════════════════════════════════════════
    try:
        stu_token = login(U_STU)
    except Exception as e:  # noqa: BLE001
        stu_token = ""
        print(f"    （学生登录被拒：{e}）")
    if stu_token:
        cs = client(stu_token)
        r = cs.get(api(f"/entries/?node_id={node_free}"))
        check("F1 学生读条目 → 403（L1 起）", r.status_code == 403,
              f"HTTP {r.status_code}")

    # ══════════════════════════════════════════════════════════
    section("G · 采纳（adopt）仍只给学校账户")
    # ══════════════════════════════════════════════════════════
    r = calice.post(api("/entries/adopt/"),
                    {"entry_ids": [eid2]}, format="json")
    check("G1 教师采纳条目 → 403（机构表态，不是个人动作）",
          r.status_code == 403, f"HTTP {r.status_code}")

    # ══════════════════════════════════════════════════════════
    section("I · 软删的条目不许再被计数（关联表没有 deleted_at）")
    # ══════════════════════════════════════════════════════════
    # ★ 这一节是**真机截图发现的**：面板列出 3 条，上方卡片写「4 条」。
    #   根因是 `knowledge_entry_node` 是纯关联表，软删条目后关联行还在，
    #   而经关联表计数时只过滤了 `entry__status=ACTIVE`、没过滤
    #   `entry__deleted_at` —— 数字虚高一条，且**永远不会自己恢复**。
    course_id = KnowledgeNode.objects.get(pk=node_free).course_id

    def node_entry_count() -> int:
        # ★ 用 alice 自己的身份读：课程树现在是**她私有的**
        #   （`can_read_course()` 只放行创建者），学校账户读不到会 404，
        #   计数返回 -1 —— 看起来像「计数接口坏了」，其实是身份用错了。
        rr = calice.get(f"{KN}/courses/{course_id}/nodes/")
        items_ = (body(rr).get("data") or {}).get("items") or []
        row_ = next((x for x in items_ if x.get("id") == node_free), None)
        return int(row_.get("entry_count") if row_ else -1)

    c0 = node_entry_count()
    made4 = create_entry(calice, node_id=node_free, tag="甲计数")
    c1 = node_entry_count()
    check("I1 新建后知识点条目计数 +1", c1 == c0 + 1, f"{c0} → {c1}")

    r = calice.delete(api(f"/entries/{made4['data'].get('id')}/"))
    c2 = node_entry_count()
    check("I2 软删后计数回到原值（不被已删行虚增）", c2 == c0, f"{c0} → {c1} → {c2}")

    r = calice.get(api(f"/entries/?node_id={node_free}"))
    listed = [i.get("id") for i in
              ((body(r).get("data") or {}).get("items") or [])]
    check("I3 已删条目不再出现在列表里", made4["data"].get("id") not in listed,
          f"listed={listed}")

    # ══════════════════════════════════════════════════════════
    section("H · 列表 SQL 数不随行数线性增长（不许 N+1）")
    # ══════════════════════════════════════════════════════════
    with CaptureQueriesContext(connection) as one:
        ca.get(api(f"/entries/?node_id={node_free}&page_size=1"))
    with CaptureQueriesContext(connection) as many:
        ca.get(api(f"/entries/?node_id={node_free}&page_size=100"))
    # 认证与分页的固定开销各占几次，这里只关心**差额**
    growth = len(many) - len(one)
    check("H1 页大小 1 → 100 时 SQL 增量 ≤ 3（无逐行查询）",
          growth <= 3, f"{len(one)} → {len(many)}（+{growth}）")

    return 0


def main() -> int:
    print("=" * 78)
    print(f"知识库条目归属与写权限 · 回归（engine={ENGINE}）")
    print("=" * 78)

    adopt_residue()
    base = counts()
    print("\n启动基线：")
    for k, v in base.items():
        print(f"    {k:20s} {v}")

    floor = max_audit_id()
    rc: int | None = None
    try:
        rc = _run(base)
    finally:
        try:
            cleanup(floor)
        except Exception as e:  # noqa: BLE001
            print(f"★ 清理抛异常：{type(e).__name__}: {e}")
        after = counts()
        print("\n" + "=" * 78)
        print("清理后回到基线 · 核对")
        print("=" * 78)
        ok = True
        for k, v in base.items():
            same = after.get(k) == v
            ok = ok and same
            print(f"    {k:20s} {v} -> {after.get(k)}"
                  + ("  ✓" if same else "  ✗ 未回到基线"))
        diff = "；".join(f"{k}:{v}->{after.get(k)}"
                        for k, v in base.items() if after.get(k) != v)
        check("★★★ 清理后所有计数回到启动基线（无残留）", ok, diff or "全部一致")
        if FAIL:
            print(f"\n失败 {FAIL} 项：")
            for x in FAILED:
                print(f"  ✗ {x}")
        print("\n" + "=" * 78)
        print(f"通过 {PASS} 项，失败 {FAIL} 项")
        print("=" * 78)
        if rc not in (0, None):
            print(f"（_run 返回 {rc}）")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
