"""AI 模块测试的共享夹具。

★ 为什么提到 `conftest.py`：`world` / `echo` 原来只在 `test_generation.py`
  里定义，新增的提示词用例（`test_existing_questions_prompt.py`）需要
  **同一份**机构/知识点/回放脚本。复制一份的话，两处 `world` 一旦分叉
  （比如一边补了知识点、另一边没补），就会出现「同一个功能两组测试
  互相矛盾却都绿」—— 这类分叉在本项目已经发生过（组卷判据双写）。
"""

from __future__ import annotations

import pytest

from apps.accounts.models import Role, User
from apps.ai.providers import EchoProvider, register
from apps.knowledge.models import (
    Course,
    KnowledgeEntry,
    KnowledgeEntryNode,
    KnowledgeNode,
)
from apps.org.models import Org, OrgType


@pytest.fixture(autouse=True)
def _keep_db_connection(monkeypatch):
    """★ 屏蔽 task 里的 `close_old_connections()`。

    那是 **worker 语义**：长驻进程里丢弃可能已过期的连接，避免
    「server has gone away」。但 pytest 在同一个线程里包着事务跑，
    提前关连接会让后续查询全部 `OperationalError: the connection is closed`
    —— 看起来像「生题落库失败」，其实是测试环境不适用（V-40）。

    ★ 不能靠「测试里不调 task 体」绕开：task 体的状态机落库本身就要测。
    """
    import django.db

    monkeypatch.setattr(django.db, "close_old_connections", lambda: None)


@pytest.fixture()
def world():
    """机构 + 老师 + 课程 + 知识点 + 两条知识库条目。

    ★ 两条条目而不是一条：闸门默认阈值是 1，但只造 1 条时
      「闸门检索」与「按 id 取正文」两步会走同一行，
      取正文那步的排序逻辑就测不出来。
    """
    org = Org.objects.create(name="ZFAI 生题测试校", type=OrgType.SCHOOL)
    teacher = User.objects.create_user(
        username="ai_t1", password="x", role=Role.TEACHER, org=org,
    )
    course = Course.objects.create(
        org=org, name="机械基础", code="JXJC",
    )
    node = KnowledgeNode.objects.create(
        org=org, course=course, subject="JXJC", name="螺纹连接",
        code="JXJC-C01-T01-K01",
    )
    entries = []
    for i, (title, body) in enumerate([
        ("螺纹的自锁条件", "螺纹升角小于当量摩擦角时，连接具有自锁性。"),
        ("预紧力控制", "预紧力过大会使螺栓屈服，常用扭矩法或转角法控制。"),
    ], start=1):
        e = KnowledgeEntry.objects.create(
            org=org, course=course, title=title, content=body,
        )
        KnowledgeEntryNode.objects.create(
            org=org, entry=e, node=node, weight=1.0,
        )
        entries.append(e)

    # ★★ 必须充值，否则编排层在**调模型之前**就以「余额不足」拦下。
    #
    #   这不是测试的额外工作，而是产品真实行为：AI 生题要消耗积分，
    #   余额为 0 时老师点生题会得到 402「还差 x 积分」。
    #   不充值的话这一组测试会全红在 `CreditInsufficient` 上，
    #   看起来像「生题代码写错了」。
    from decimal import Decimal

    from apps.billing.services import grant_to_user

    grant_to_user(
        org_id=org.id, user_id=teacher.id,
        amount=Decimal("1000"), period="2026-10",
    )
    return {
        "org": org, "teacher": teacher, "course": course, "node": node,
        # ★ 条目本身也要给出来：引证契约要求每道题申报 `cited_entry_ids`，
        #   而合法的 id 只有本次注入的这几条 —— 用例必须拿真实 id，
        #   不能用硬编码的数字（那会在别的机构/别的库里指向不存在或越界）。
        "entries": entries,
        "entry_ids": [e.id for e in entries],
    }


@pytest.fixture()
def echo():
    """替换全局 echo provider，测试结束后还原。

    ★ 必须还原：注册表是进程级全局的，不还原会让**后续所有测试**
      都拿到这个带 script 的实例，表现为「另一组测试莫名其妙地
      拿到生题的 JSON」。
    """
    from apps.ai.providers import get_provider

    old = get_provider("echo")

    def install(script):
        p = EchoProvider(script=script)
        register(p)
        return p

    yield install
    register(old)
