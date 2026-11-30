"""数据作用域（scope）· 三级账户能看见多少数据。

★★ 角色只回答「能不能调这个接口」；**能看见多少数据**由本模块决定。

    以前所有列表接口都走 `filter(org_id=user.org_id)`，
    于是**任何一个教师都能看到全校所有班级的成绩**。
    一所 60 个班、120 名教师的学校，新入职老师登录后能看到
    全校三年的学情 —— 这不是权限设计，是没设计。

═══════════════════════════════════════════════════════════════════
 四个作用域
═══════════════════════════════════════════════════════════════════

  `PLATFORM`      系统管理员   跨校**聚合**（学校数、题库健康度、AI 用量）
                               ★ 不含姓名、成绩明细、试卷内容
  `ORG_ALL`       学校平台账户 本校全部数据（管理视角：离职移交、纠错）
  `OWN`           教师        只有自己创建的数据
  `SELF`          所有登录账号 个人中心、自己的操作日志

★★ 教师是「数据的主人」，不是「学校数据的使用者」（2026-10-21 定稿）

  业务规则：**学校不统一建班，只授权教师账号；班级由教师自建，
  教师只能看到自己的数据。**

  所以这里的 `OWN` 不是「收窄后的一档」，而是教师的常态：

    - 班级：只看 `owner_id=自己`（或被指派为班主任）的班
    - 试卷、题目、知识库条目、作业：只看 `created_by=自己`
    - 成绩与学情：只看落在自己班里 / 自己作业上的

  ★ 与旧版的关键差异：旧版只收窄成绩学情，**试卷与题库是校内共享**的
    （理由是「教师之间要借卷」）。新规则把共享也关掉了 —— 需要共享
    时走「公共题库」（上传 → 管理员审核 → 全校可见），
    而不是靠「同校即可见」。前者可追溯、可下架，后者不可。

  ★ 学校平台账户保留 `ORG_ALL`：它不是「另一个教师」，而是管理者。
    离职移交、建错班纠错、检查教学进度都需要它看得到全校。
    这不会破坏教师隔离 —— 教师看不到学校账户，反之才成立。
"""

from __future__ import annotations

from enum import Enum

from django.db.models import Q, QuerySet


class Scope(str, Enum):
    """数据作用域。数值越大能看到越多。"""

    SELF = "SELF"
    OWN_TEACHING = "OWN_TEACHING"
    ORG_ALL = "ORG_ALL"
    PLATFORM = "PLATFORM"


#: 作用域的等级（用于比较：能否看到 >= 某级）
_SCOPE_RANK: dict[str, int] = {
    Scope.SELF.value: 0,
    Scope.OWN_TEACHING.value: 10,
    Scope.ORG_ALL.value: 20,
    Scope.PLATFORM.value: 30,
}


def scope_of(user) -> str:
    """取用户的当前作用域。

    ★ 判据顺序不能反：先看是不是系统管理员（`org` 通常为空），
      再看是不是学校平台账户，最后才落到教师。
      `is_school_admin()` 对系统管理员也返回 True（高级别天然可做
      低级别的事），所以必须先判 L3。
    """
    from apps.common.permissions import (
        is_school_admin,
        is_system_admin,
        is_teacher,
    )

    if not (user and getattr(user, "is_authenticated", False)):
        return Scope.SELF.value
    if is_system_admin(user):
        return Scope.PLATFORM.value
    if is_school_admin(user):
        return Scope.ORG_ALL.value
    if is_teacher(user):
        return Scope.OWN_TEACHING.value
    return Scope.SELF.value


def scope_rank(user) -> int:
    return _SCOPE_RANK.get(scope_of(user), 0)


def can_see(user, scope: str) -> bool:
    """用户能否看到某级别的作用域。"""
    return scope_rank(user) >= _SCOPE_RANK.get(str(scope), 99)


# ══════════════════════════════════════════════════════════════
#  「我所教的班」怎么算
# ══════════════════════════════════════════════════════════════


def teacher_classroom_ids(user) -> set[int]:
    """教师能看到教学数据的班级 id 集合。

    ★★ 判据是**归属**，不是推断（2026-10-21 改口径）：

       1. `Classroom.owner` —— 他创建的班（业务规则：班级由教师自建）
       2. `Classroom.head_teacher` —— 学校指派他为班主任的班
          （学校不建班，但仍可能把某人标成某班班主任，这层要认）

    ★ 旧口径是「班主任的班 ∪ 他布置过作业的班」。后者是**推断**，
      因为当时班级归学校、没有归属字段。现在 `owner` 落地了，
      推断就该退场 —— 保留它只会让「我给别人的班布置过一次作业」
      变成长期可见权限，这正好是本次要堵的方向。

    ★ 结果缓存在 user 实例上（一次请求一个实例），避免每个
      selector 各查一遍。
    """
    cached = getattr(user, "_zf_classroom_ids", None)
    if cached is not None:
        return cached

    ids: set[int] = set()
    org_id = getattr(user, "org_id", None)
    if not org_id:
        user._zf_classroom_ids = ids
        return ids

    from django.db.models import Q

    from apps.org.models import Classroom

    ids.update(
        Classroom.objects.filter(org_id=org_id)
        .filter(Q(owner_id=user.pk) | Q(head_teacher_id=user.pk))
        .values_list("id", flat=True)
    )

    ids.discard(None)
    user._zf_classroom_ids = ids
    return ids


def owns_classroom(user, classroom_id: int) -> bool:
    """这个班是不是他的（含被指派为班主任）。"""
    from apps.org.models import Classroom

    return Classroom.objects.filter(
        pk=int(classroom_id),
    ).filter(
        Q(owner_id=user.pk) | Q(head_teacher_id=user.pk)
    ).exists()


def can_manage_classroom(user, classroom_id: int) -> bool:
    """能否**修改/删除**某班级及其名册 —— 布尔版。

    ★★ 判据只能有一份：`assert_classroom_manage` 与班级列表里的
      `can_manage` 字段都走这里。分两处写一定会漂移，而**漂移时不报错**：
      老师看到能点的「保存」，点下去才 403。

    ★ L3 系统管理员这里是**拒绝**的（平台不碰教学数据）。这条最反直觉 ——
      前端若按「管理员什么都能改」给按钮，就是对所有人说假话。

    ★★ 这里**刻意不用** `teacher_classroom_ids()` 的实例缓存：
      那个集合是「当前用户能看见哪些班」的快照，而**同一请求里刚建出来的班
      不在快照里**。建班接口要用它给响应填 `can_manage`，走缓存就会把
      自己刚建的班报成「只读」—— 界面于是不给保存按钮，而且不报错。
      改成单行 `exists()` 查询：与 `assert_classroom_manage` 原来的开销一致。
    """
    scope = scope_of(user)

    if scope == Scope.PLATFORM.value:
        return False
    if scope == Scope.ORG_ALL.value:
        return True
    if scope == Scope.OWN_TEACHING.value:
        return owns_classroom(user, classroom_id)
    return False


def assert_classroom_manage(user, classroom_id: int,
                            what: str = "该班级") -> None:
    """能否**修改/删除**某班级及其名册。

    - L3 系统管理员：拒绝（平台不碰教学数据）
    - L2 学校平台账户：放行本校（离职接管、纠错）
    - L1 教师：必须是**自己建的班**（或被指派为班主任的班）
    - 其他：拒绝

    ★ 与 `assert_classroom_scope`（只读）分开写，是因为两者的
      L2 语义相同但命名意图不同：读和管理将来可能分岔
      （例如学校账户可读全校，但只允许改「已停用教师」的班）。
      现在合并成一行也不省事，反而让半年后的人不敢动。

    ★ 判据本身在 `can_manage_classroom()`，这里只负责**分段文案**：
      同一条拒绝，教师要知道「你不是创建者」，管理员要知道「平台不碰教学数据」。
    """
    if can_manage_classroom(user, classroom_id):
        return

    scope = scope_of(user)
    if scope == Scope.PLATFORM.value:
        _forbidden(f"系统管理员不能修改{what}", scope=scope)
    if scope == Scope.OWN_TEACHING.value:
        _forbidden(f"你不是{what}的创建者，无权修改",
                   classroom_id=classroom_id)
    _forbidden("需要教师及以上权限", scope=scope)


# ══════════════════════════════════════════════════════════════
#  「内容型对象」的读写边界（题目 / 试卷）
# ══════════════════════════════════════════════════════════════
#
#  ★★ 2026-11-22 补：**可见与可写必须一起收**。
#
#     在此之前 `update_question` / `delete_question` 只校验状态与引用，
#     `update_paper` / `delete_paper` 只校验 org，四处都**不看 created_by**。
#     而列表早已按「自己 + 学校公共」放行 —— 于是任何一个教师
#     都能 PATCH/DELETE 同校另一位老师的题与卷（实测 200）。
#     这个洞不会报错、不会告警，删掉就软删了，审计里只留一个 operator_id。
#
#     判据只此一处：`scope_queryset` 决定**能看见哪些行**，
#     下面三个函数决定**单条能不能读/改**。两边都改才算收干净。


def can_access_content(user, obj, *, owner_field: str = "created_by_id") -> bool:
    """能否**读**某条内容型对象（题目、试卷、作业）。

    - L3 系统管理员：**拒绝**（平台只做聚合，不碰教学明细）——与
      `scope_queryset(allow_platform=False)` 返 `none()` 保持一致，
      否则「列表看不到、按 id 却能打开」。
    - L2 学校平台账户：本校全部（离职移交、纠错、资产页查看）。
    - L1 教师：只有自己建的。
    - 其他：拒绝。

    ★★ 这是**读**判据，不是写判据。写请用 `can_write_content()`。
      两者在「学校平台账户」上口径不同（读=本校全部，写=只有自己的），
      这是 D1 定稿要求的「管理员看得到、改不动」。

    ★ `owner_field` 不给默认值兜底：字段名写错要**立刻 AttributeError**，
      不能静默变成「谁都无权」或「谁都有权」。同理 `org_id` 直接取属性，
      不写 `getattr(..., None)`。
    """
    scope = scope_of(user)

    if scope == Scope.PLATFORM.value:
        return False

    obj_org = obj.org_id
    user_org = getattr(user, "org_id", None)
    if not user_org or obj_org != user_org:
        return False

    if scope == Scope.ORG_ALL.value:
        return True

    if scope == Scope.OWN_TEACHING.value:
        return getattr(obj, owner_field) == user.pk

    return False


def can_read_content(user, obj, *, owner_field: str = "created_by_id") -> bool:
    """**读**判据的规范名；`can_access_content()` 是它的历史别名。

    ★ 保留两个名字的理由：D1 定稿写的是「拆成 `can_read_content` /
      `can_write_content`」，而 `can_access_content` 已被题库/试卷多处引用
      （改名要动十几个调用点，收益只是名字好看）。所以**规范名在这里**，
      旧名是薄封装 —— 两者永远同实现，不会漂移。
      新代码请用 `can_read_content`，读起来与 `can_write_content` 成对。
    """
    return can_access_content(user, obj, owner_field=owner_field)


def can_write_content(user, obj, *, owner_field: str = "created_by_id") -> bool:
    """能否**改**某条内容型对象（题目、试卷、作业）。

    ★★ 为什么必须与 `can_access_content()` 分成两份（D1 定稿，2026-11-22）：

      D1 要求「管理员对**教师**的资产**只读**」。而 `can_access_content()`
      对学校平台账户返回 True，且当初同时被读端点与写端点使用：

        · 只改它一处 → 管理员连读都读不到，资产页立刻全空；
        · 不改 → 「只读」根本没生效。

      实测证据（2026-11-23 复核批次 A/B 时发现）：admin 对教师题调用
      `assert_content_writable()` **通过**，PATCH 返 200 —— 与定稿的
      「改不动（403）」正好相反。而这个洞从界面上看不出来：admin 日常
      列表按新口径已收窄到自己，只有知道 id 才能碰到它。

      所以拆成两份，各自可独立演进：
        · 读：ORG_ALL → 本校全部（资产页要看得见，纠错要能对照）
        · 写：ORG_ALL → **只有自己创建的**（与教师完全同口径）

      ★ 两者都不含 PLATFORM：系统管理员只做跨校聚合，不碰教学明细。
    """
    scope = scope_of(user)

    if scope == Scope.PLATFORM.value:
        return False

    obj_org = obj.org_id
    user_org = getattr(user, "org_id", None)
    if not user_org or obj_org != user_org:
        return False

    # ★ 这里 ORG_ALL 与 OWN_TEACHING / SELF **同口径**：只认创建者。
    #   把 `if scope == Scope.ORG_ALL: return True` 抄过来（读判据里有这行）
    #   就等于把「只读」作废，而且不会有任何报错。
    owner = getattr(obj, owner_field)
    if owner is None:
        # ★★ 无主资产（`created_by IS NULL`）只放开给管理员（V-184，2026-11-23）。
        #   实测本地库 2000 道题里 **1985 道** `created_by` 为空 ——
        #   历史导入与系统产出的那些。一律按「只认创建者」判，它们就变成
        #   **谁都改不了**的死数据：管理员点编辑 → 403，而文案写着
        #   「属于其他教师」（其实没有那个人），他会去查权限配置。
        #   无主 ≠ 他人所有：本校管理员应该能接管维护（这正是资产页的用途，
        #   D1 只禁止改**他人的**）。教师仍然不行 —— 否则任何教师都能改
        #   历史题，等于把「一人一棵树」又破一个口子。
        return scope == Scope.ORG_ALL.value

    return owner == user.pk


def assert_content_readable(user, obj, what: str = "该内容",
                            **extra) -> None:
    """读不到就 404 语义之外的 403 —— 用于详情接口。"""
    if can_access_content(user, obj):
        return
    _forbidden(f"你无权查看{what}", **extra)


def can_read_question(user, question) -> bool:
    """**题目**详情的读判据 = 通用内容读判据 ∪ 已审核的公共题。

    ★★ 为什么需要这条特化（V-179，2026-11-23 批次 E 发现）：

      公共题库里的题 `org_id` 是**平台机构**，而读它的人来自各学校。
      通用 `can_read_content()` 第一刀就是 `obj_org != user_org → False`，
      于是 B 校教师点开公共题库里的一道题 → 403 ——
      而那道题在列表里明明白白列着（`for_org()` 放行已审公共题）。

      这个洞在看板上完全看不出：「公共题库点不开题」会被当成加载慢。
      测试 `test_detail_content_url_uses_public_endpoint_for_public_figure`
      正是为它写的，红了整整一轮。

    ★ 只放行 `APPROVED`：未审 / 被驳回 / 已下架的公共题仍要走
      `public/{id}/` 那条审核专用路由（有归属校验），不能从这里漏出去。
    """
    if can_read_content(user, question):
        return True

    from apps.common.permissions import is_teacher
    from apps.questionbank.models import QuestionBankKind, QuestionStatus

    if not is_teacher(user):
        return False
    bank = getattr(question, "bank", None)
    if bank is None:
        return False
    return (
        question.status == QuestionStatus.APPROVED
        and bank.kind == QuestionBankKind.PUBLIC
    )


def assert_content_writable(user, obj, what: str = "该内容",
                            **extra) -> None:
    """不能改就拒，并说清原因（教师 vs 管理员的文案不同）。

    ★ 判据是 `can_write_content()`，不是 `can_access_content()` —— 见前者
      的 docstring。混用会让「管理员只读」这条定稿静默失效。

    ★ 状态码有两种：一般「不是你的」是 403；**公共库资产**是 409
      （`QUESTION_BANK.INVALID_STATE`，契约见统一执行计划 §1009）——
      它不是权限不足，而是「这份数据只能引用、不能就地改」。
    """
    if can_write_content(user, obj):
        return

    scope = scope_of(user)
    owner = getattr(obj, "created_by_id", None)
    if scope == Scope.PLATFORM.value:
        _forbidden(f"系统管理员不能修改{what}", scope=scope, **extra)

    # ★★ 公共库的资产：写操作一律 409，并指向**唯一可做的动作**
    #   （2026-11-23 补，双轨定稿见《七大模块-统一执行计划-v2》§1009）。
    #
    #   为什么非得单开一支：批次 E 按 D1「管理员只读」删掉了 `ORG_ALL` 的
    #   早返回之后，外校管理员 PATCH 公共题先落到下面「属于其他教师，
    #   资产管理页只支持查看」——403 确实拦住了，但**文案是错的**：
    #   公共题不是某位教师的私产，它就在公共库里；教师该做的不是「去资产页
    #   看看就算了」，而是「下载到本校私有库再改」。这句话把唯一出路指丢了。
    #
    #   ★ 判据用 isinstance 而不是 `getattr(obj, "bank", None)`：
    #     后者在「字段名记错」时恒为 None，会静默退化成 403 而不是报错。
    from apps.questionbank.models import Question, QuestionBankKind

    if isinstance(obj, Question):
        bank = obj.bank
        if bank is not None and bank.kind == QuestionBankKind.PUBLIC:
            from apps.common.exceptions import ErrorCode, ZfError

            raise ZfError(
                ErrorCode.QUESTION_BANK_INVALID_STATE,
                detail=(
                    f"{what}在公共库中，不能直接修改；"
                    f"如需改动请先下载到本校私有库"
                ),
                extra=extra or None,
            )

    if owner is None:
        # ★ 无主资产：教师看到的必须是「这是历史数据」，不是「不是你的」。
        #   写成「你不是创建者」会让教师以为是别人建的，去找人协调。
        _forbidden(
            f"{what}是历史导入的无主数据，只有学校管理员可以修改；"
            f"如需维护请联系管理员",
            scope=scope, **extra,
        )
    if scope == Scope.ORG_ALL.value:
        # ★ 管理员碰到别人的东西：说清「不是没权限，是这里只读」，
        #   并指向真正能用的地方（资产页）。否则他会以为是系统坏了。
        _forbidden(
            f"{what}属于其他教师，资产管理页只支持查看，不支持修改",
            scope=scope, readonly=True, **extra,
        )
    if scope == Scope.OWN_TEACHING.value:
        _forbidden(f"你不是{what}的创建者，只能修改自己创建的",
                   scope=scope, **extra)
    _forbidden(f"你无权修改{what}", scope=scope, **extra)


# ══════════════════════════════════════════════════════════════
#  查询集收窄
# ══════════════════════════════════════════════════════════════


def scope_queryset(
    qs: QuerySet,
    user,
    *,
    org_field: str = "org_id",
    owner_field: str | None = "created_by",
    classroom_field: str | None = None,
    allow_platform: bool = False,
) -> QuerySet:
    """按作用域收窄查询集。

    参数：
      `org_field`       机构字段名（几乎都叫 `org` → `org_id`）
      `owner_field`     归属人字段名；传 `None` 表示该表没有归属人概念
      `classroom_field` 班级字段名；教师作用域会放行「自己教的班」
      `allow_platform`  系统管理员是否放行全量。

        ★ 默认 **False**：系统管理员对成绩/试卷/名册**只有聚合读**，
          明细查询返回空集而不是全量。要跨校聚合请显式传 True，
          并在视图里只做 `count` / `aggregate`，不返回行。

    ★ 教师且 `owner_field` / `classroom_field` 都没给时返回 `none()`：
      宁可空列表，也不能悄悄退化成「全校可见」。
    """
    scope = scope_of(user)

    if scope == Scope.PLATFORM.value:
        return qs if allow_platform else qs.none()

    if scope == Scope.ORG_ALL.value:
        org_id = getattr(user, "org_id", None)
        return qs.filter(**{org_field: org_id}) if org_id else qs.none()

    if scope == Scope.OWN_TEACHING.value:
        cond = Q()
        has_cond = False
        if owner_field:
            cond |= Q(**{owner_field: user.pk})
            has_cond = True
        if classroom_field:
            ids = teacher_classroom_ids(user)
            if ids:
                cond |= Q(**{f"{classroom_field}__in": ids})
                has_cond = True
        if not has_cond:
            return qs.none()
        # ★ 仍然限定在本机构内：教师不应该因为某条脏数据的 org 不对
        #   而看到别校的内容。
        org_id = getattr(user, "org_id", None)
        base = qs.filter(**{org_field: org_id}) if org_id else qs
        return base.filter(cond)

    # SELF：只按归属人
    if not owner_field:
        return qs.none()
    return qs.filter(**{owner_field: user.pk})


def deny_platform_detail(user, what: str = "该数据"):
    """系统管理员访问教学明细时抛 403。

    ★ 为什么不返回空列表：空列表会让平台方以为「这家学校没有成绩」，
      而实际是「你没权限看」。两种情况要给的反馈完全不同。
    """
    from apps.common.exceptions import ErrorCode, ZfError

    if scope_of(user) == Scope.PLATFORM.value:
        raise ZfError(
            ErrorCode.AUTH_FORBIDDEN,
            detail=f"系统管理员只能查看{what}的跨校汇总，不能查看明细",
            extra={"scope": Scope.PLATFORM.value},
        )


# ══════════════════════════════════════════════════════════════
#  资产列表：**默认只看自己的**（D1 定稿，2026-11-22）
# ══════════════════════════════════════════════════════════════
#
#  ★★ 为什么不能只靠 `scope_queryset`：
#
#     `scope_queryset` 对学校平台账户（`ORG_ALL`）放行**本校全部** ——
#     这是 2026-10 为「离职移交、检查进度」保留的管理视角。
#     用户 2026-11-22 定的口径是：**管理员日常视图也只能看自己的**，
#     要看某位教师的资产，必须进独立的「资产管理」页并**显式选择**该教师。
#
#     两者差一句话：「学校账户能看全校」变成了「学校账户能看全校，
#     但要先说清楚看谁的」。差别在于列表里不会再出现
#     「我的 3 道 + 别人的 1946 道混在一起、分不清谁的」。
#
#  ★★ 这个函数**只管列表/统计的取数**；单条的读/写判据是
#     `can_access_content()`（读）/ `can_write_content()`（写）。
#     两边必须一起用：列表用 `scope_assets`，详情读用
#     `assert_content_readable`，写用 `assert_content_writable`。
#
#     2026-11-23 复核批次 A/B 时补记：这三件事当初只拆了「列表」，
#     单条写还在用读判据 ⇒ 列表收窄了，admin 仍能按 id 改教师的题
#     （实测 PATCH 200）。现在读写各一份，且 `assert_asset_readonly()`
#     仍然保留给资产页自己的只读端点 —— 它只作用于资产页，不假装
#     能替所有写端点兜底。


def resolve_asset_owner(user, owner_id=None) -> int:
    """把 `?owner_id=` 解析成「这次要展示谁的资产」。

    - 不传 → **自己**（任何角色都一样，包括学校平台账户）；
    - 传自己 → 自己；
    - 传别人 → 只有学校平台账户/系统管理员可以，且教师必须同机构。

    ★ 越权时抛 403 而不是静默改回「看自己」：
      `?owner_id=999` 静默变成「看自己」，管理员会以为「这个教师没资产」。
    """
    from apps.common.exceptions import ErrorCode, ZfError

    me = user.pk
    if owner_id in (None, "", me):
        return me

    try:
        target_id = int(owner_id)
    except (TypeError, ValueError):
        raise ZfError(ErrorCode.COMMON_VALIDATION_ERROR,
                      detail="owner_id 必须是整数")

    scope = scope_of(user)
    if scope not in (Scope.ORG_ALL.value, Scope.PLATFORM.value):
        raise ZfError(
            ErrorCode.AUTH_FORBIDDEN,
            detail="只能查看自己的资产；查看他人资产需要平台管理员权限",
            extra={"owner_id": target_id},
        )

    from apps.accounts.models import User

    target = User.objects.filter(pk=target_id, deleted_at__isnull=True).first()
    if target is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="该账号不存在")

    my_org = getattr(user, "org_id", None)
    if scope == Scope.ORG_ALL.value and target.org_id != my_org:
        # ★ 404 而不是 403：跨机构时连「这个人存在」都不该泄露
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="该账号不存在")

    return target.pk


def scope_assets(
    qs: QuerySet,
    user,
    *,
    owner_id=None,
    owner_field: str = "created_by",
    org_field: str = "org_id",
) -> QuerySet:
    """资产类列表的收窄：**只看指定的那个人**（默认是自己）。

    用法（题/卷/作业/课程/知识条目等「谁建的归谁」的表）：

        >>> qs = scope_assets(qs, request.user, owner_id=q.get("owner_id"))

    ★ 与 `scope_queryset` 的区别只有一条：`ORG_ALL` 不再等同于「本校全部」。
      教师/学校账户看到的行数完全一样（都是自己的），**唯一改变的是
      管理员的默认视图**。这正是 D1 要的效果，也是改动风险最低的做法。
    """
    owner_pk = resolve_asset_owner(user, owner_id)

    # 系统管理员不给自己留明细列表（平台只做聚合）。
    # ★ 但显式指定 `owner_id` 时放行 —— 那是「资产管理」页，本身就是
    #   一次性查看某位教师的资产，与「平台日常浏览教学明细」不是一回事。
    if scope_of(user) == Scope.PLATFORM.value and owner_id in (None, ""):
        return qs.none()

    q = qs.filter(**{owner_field: owner_pk})
    my_org = getattr(user, "org_id", None)
    if my_org:
        q = q.filter(**{org_field: my_org})
    return q


def assert_asset_readonly(user, what: str = "该资产") -> None:
    """资产页里对**他人**资产只能读：写操作一律 403。

    ★ 单独成一个函数，是因为「读得到」与「改得动」现在是两件事：
      管理员在资产页读得到教师的题，但改不动。
      如果把这条塞进 `can_access_content`，教师自己的资产也会跟着变成只读。
    """
    from apps.common.exceptions import ErrorCode, ZfError

    raise ZfError(
        ErrorCode.AUTH_FORBIDDEN,
        detail=f"{what}属于其他教师，资产管理页只支持查看，不支持修改",
        extra={"readonly": True},
    )


# ══════════════════════════════════════════════════════════════
#  教学数据的断言式守卫（视图入口调用，异常即 403）
# ══════════════════════════════════════════════════════════════


def _forbidden(detail: str, **extra):
    from apps.common.exceptions import ErrorCode, ZfError

    raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail=detail,
                  extra=extra or None)


# ══════════════════════════════════════════════════════════════
#  公共题审核范围（决策 D3）
# ══════════════════════════════════════════════════════════════


def content_review_org_id(user) -> int | None:
    """公共题审核看哪个机构的提交。`None` = 全部机构（仅系统管理员）。

    ★★ 为什么 `ORG_ADMIN` 只能审**本机构**提交的题（D3 定稿）：

      审核队列里带「来源机构」与提交备注。让学校平台账户看到别校
      在提交什么，等于把同行的教学家底与命题风格暴露给竞争对手 ——
      而这件事在功能测试里完全看不出来（同一个测试账号永远只有本校数据）。

    ★ 系统管理员（`PLATFORM_ADMIN`，`org` 通常为空）保留全局审核能力：
      它是平台运维的最后一道口子，某一所学校失联时得能代为处理。

    ★ 返回 `None` 与返回 `0` 必须区分：`0` 会被 `filter(org_id=0)` 当成
      「查一个不存在的机构」，结果队列永远是空 —— 界面上看起来像
      「没人提交过」，而不是「你没权限」。所以无机构的非系统管理员
      在这里直接 403，不留一条静默的空列表。
    """
    from apps.common.permissions import is_system_admin

    if is_system_admin(user):
        return None
    org_id = getattr(user, "org_id", None)
    if not org_id:
        _forbidden("当前账号未绑定机构，无法审核公共题")
    return int(org_id)


def in_review_scope(user, question) -> bool:
    """这道公共题是否落在该用户的审核范围内（**只判归属，不判角色**）。

    ★★ 为什么不在这里判「是不是学校平台账户」：

      `review_public` 是 service 层函数，它的既有契约是「调用方已经过
      权限校验」——视图用 `IsSchoolAdmin` 把关，service 只管数据。
      在这里加一条角色判据，等于让 service 同时管两件事，
      结果是**所有直接调 service 的测试与脚本全部炸掉**
      （它们传的是教师账号，因为角色那关本来就不在 service 里）。

      角色归视图、归属归 service —— 各判一件事，两边都不会漏。

    ★★ 为什么 `ORG_ADMIN` 只能审**本机构**提交的题（D3 定稿）：

      审核队列里带「来源机构」与提交备注。让学校平台账户看到别校
      在提交什么，等于把同行的教学家底与命题风格暴露给竞争对手 ——
      而这件事在功能测试里完全看不出来（同一个测试账号永远只有本校数据）。

    ★ 系统管理员（`PLATFORM_ADMIN`，`org` 通常为空）保留全局审核能力：
      它是平台运维的最后一道口子，某一所学校失联时得能代为处理。

    ★★ **平台机构的账号也算平台审核员**。公共库的副本本来就归平台机构
      （`submit_to_public` 把它挂在 `require_platform_org()` 下），
      审核它的人自然是平台侧的人。一所学校的平台管理员审的是
      **他自己学校提交的**，不是平台机构里那些题。
    """
    from apps.common.permissions import is_system_admin

    if is_system_admin(user):
        return True
    org_id = getattr(user, "org_id", None)
    if not org_id:
        return False
    submit_org = (getattr(question, "source_ref", None) or {}).get(
        "submitted_from_org_id"
    )
    # ★ 判据是「**有来源机构且不是你的** → 拒」，不是「来源机构必须是你」。
    #   两种「没有来源机构」的题都必须放行：
    #     · 平台自己造的公共题（`submit_to_public` 之外造出来的）
    #     · 双轨改造前的历史公共题（`source_ref` 为空）
    #   它们不存在「别校的题」这回事；一律拒会出现「本校管理员审不了
    #   平台下发的备课题」这种说不通的结果。
    if submit_org is None:
        return True
    if int(submit_org) == int(org_id):
        return True

    from apps.org.services import OrgService

    platform = OrgService.get_platform_org()
    return platform is not None and int(org_id) == int(platform.id)


def assert_classroom_scope(user, classroom_id: int | None,
                           what: str = "该班级") -> None:
    """能否查看某班级的教学数据（成绩、名册、学情）。

    - L3 系统管理员：**拒绝**（只能看跨校汇总）
    - L2 学校平台账户：放行（限本校，由 `org_id` 过滤兜底）
    - L1 教师：必须是**所教班级**
    - 其他：拒绝
    """
    scope = scope_of(user)

    if scope == Scope.PLATFORM.value:
        _forbidden(f"系统管理员只能查看{what}的汇总统计，不能查看明细",
                   scope=scope)
    if scope == Scope.ORG_ALL.value:
        return
    if scope == Scope.OWN_TEACHING.value:
        if classroom_id is None:
            return      # 没有班级维度（如「我创建的作业」），交给 owner 过滤
        if int(classroom_id) not in teacher_classroom_ids(user):
            _forbidden(f"你不在{what}任教，无权查看该班数据",
                       classroom_id=classroom_id)
        return
    _forbidden("需要教师及以上权限", scope=scope)


def assert_assignment_scope(user, assignment_id: int | None,
                            what: str = "该作业") -> None:
    """能否查看某次作业的教学数据。判据落到作业所属班级。"""
    if assignment_id is None:
        return
    from apps.assignment.models import Assignment

    classroom_id = (
        Assignment.objects.filter(pk=int(assignment_id))
        .values_list("classroom_id", flat=True)
        .first()
    )
    assert_classroom_scope(user, classroom_id, what=what)


def assert_student_scope(user, student_id: int | None,
                         what: str = "该学生") -> None:
    """能否查看某学生的成绩/学情。判据是「他是否在我教的班里」。

    ★ 学生可能同时在多个班（走班、转班）。只要在**任意一个**我教的班
      里，就放行；否则拒绝。
    """
    if student_id is None:
        return
    scope = scope_of(user)

    if scope == Scope.PLATFORM.value:
        _forbidden(f"系统管理员只能查看{what}的汇总统计，不能查看明细",
                   scope=scope)
    if scope == Scope.ORG_ALL.value:
        return
    if scope == Scope.OWN_TEACHING.value:
        from apps.org.models import ClassroomStudent

        ids = teacher_classroom_ids(user)
        if not ids:
            _forbidden(f"你还没有任教班级，无权查看{what}的数据")
        hit = ClassroomStudent.objects.filter(
            classroom_id__in=list(ids), student_id=int(student_id),
            deleted_at__isnull=True,
        ).exists()
        if not hit:
            _forbidden(f"{what}不在你任教的班级里，无权查看",
                       student_id=student_id)
        return
    _forbidden("需要教师及以上权限", scope=scope)


def scope_scores(qs: QuerySet, user) -> QuerySet:
    """成绩查询集收窄。

    ★ 走 `assignment__classroom_id` / `assignment__created_by` ——
      成绩表本身没有班级与归属人字段，它们挂在作业上。
    """
    return scope_queryset(
        qs, user,
        org_field="org_id",
        owner_field="assignment__created_by",
        classroom_field="assignment__classroom_id",
    )


# ══════════════════════════════════════════════════════════════
#  「我的 + 学校公共的」—— 内容型数据（试卷 / 题目 / 知识条目）
# ══════════════════════════════════════════════════════════════


def public_owner_ids(org_id: int | None) -> list[int]:
    """本校「内容管理员」的 id 列表。

    ★ 学校平台账户与系统管理员建的题、卷、知识条目，视为**学校公共内容**：
      统一采购的题库、教研组导入的题、学校统一印的卷，本来就该全校可用。
      教师的个人产出才是私有的。

    ★ 判据用**创建者角色的当前值**，不是建库时快照。
      这有个副作用：某人从学校账户降级为教师后，他早先建的公共内容
      会跟着变成私有 —— 那是正确的（那些内容实际是他在学校账户时期
      代表学校建的，降级后不再代表学校；真要移交走 `transfer_assets`）。
    """
    if not org_id:
        return []
    from apps.accounts.models import Role, User

    return list(
        User.objects.filter(
            org_id=org_id,
            deleted_at__isnull=True,
            role__in=[Role.ORG_ADMIN, Role.PLATFORM_ADMIN],
        ).values_list("id", flat=True)
    )


def scope_owned_or_public(
    qs: QuerySet,
    user,
    *,
    owner_field: str = "created_by",
    org_field: str = "org_id",
) -> QuerySet:
    """内容型数据的收窄：**自己的 + 学校公共的**。

    ⚠️ **2026-11-22 起不再用于题目/试卷/作业/工作台，勿新增调用。**

      它放行的范围（学校账户建的 + 无主的）**大于**写权限的判定范围，
      而当时 `update_question` / `delete_question` / `update_paper` /
      `delete_paper` 都不校验 `created_by` —— 于是「看得见」直接等于
      「改得动、删得掉」。实测：教师账号 PATCH 学校账户的草稿题返 200、
      DELETE 返 200 且软删生效。

      现在这四个域统一走 `scope_queryset`（教师只看 `created_by=自己`），
      与 `can_access_content()` 同口径。要共享走公共题库
      （上传 → 审核 → 全校可见），那条路可追溯、可下架。

      保留函数只为兼容旧测试；确需「自己的 + 公共」时，必须同时确认
      对应写端点用的是 `assert_content_writable`。

    为什么当初不是纯 `owner=自己`（历史原因，留档）：

      库里 1900+ 道题、几十张卷是学校账户统一导入的。纯按 `created_by`
      收窄，教师登录后题库立刻是空的 —— 而它们恰恰是教师最该用的资源。
      「学校建的是公共的，教师建的是自己的」既满足隔离，
      又不至于让教师第一天就没题可用。

    ★ 归属人为空的条目也放行：历史数据与脚本导入的题没有创建者，
      按公共处理比按私有处理更安全（私有会让它永久不可见、也删不掉）。
    """
    scope = scope_of(user)

    if scope != Scope.OWN_TEACHING.value:
        return scope_queryset(qs, user, owner_field=owner_field,
                              org_field=org_field)

    org_id = getattr(user, "org_id", None)
    if not org_id:
        return qs.none()

    public_ids = public_owner_ids(org_id)
    cond = (
        Q(**{f"{owner_field}_id": user.pk})
        | Q(**{f"{owner_field}__isnull": True})
    )
    if public_ids:
        cond |= Q(**{f"{owner_field}_id__in": public_ids})
    return qs.filter(**{org_field: org_id}).filter(cond)


def filter_students_in_scope(user, student_ids: list[int]) -> list[int]:
    """把一批学生 id 过滤到用户能看的人。

    ★ 用于**批量**接口（班级热力图、班级分布、导出）：
      这类接口接受 `student_ids` 参数，老师可以自己拼一串别人的学生 id，
      逐个 `assert_student_scope` 会抛 403 —— 但那样老师只是想看
      「我教的三个班」时也会因为其中一个 id 过期而整页报错。
      所以批量接口的口径是**静默过滤**，不是报错。

    - L3 系统管理员：拒绝（明细不给）
    - L2 学校平台账户：原样返回
    - L1 教师：只保留在自己任教班级名册里的
    - 其他：空
    """
    ids = [int(x) for x in (student_ids or [])]
    if not ids:
        return []

    scope = scope_of(user)
    if scope == Scope.PLATFORM.value:
        _forbidden("系统管理员只能查看学情汇总，不能查看学生明细", scope=scope)
    if scope == Scope.ORG_ALL.value:
        return ids
    if scope != Scope.OWN_TEACHING.value:
        return []

    from apps.org.models import ClassroomStudent

    classrooms = teacher_classroom_ids(user)
    if not classrooms:
        return []
    allowed = set(
        ClassroomStudent.objects.filter(
            classroom_id__in=list(classrooms),
            student_id__in=ids,
            deleted_at__isnull=True,
        ).values_list("student_id", flat=True)
    )
    return [sid for sid in ids if sid in allowed]
