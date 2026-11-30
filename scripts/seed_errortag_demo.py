"""给 U32 前端做真机验证用的演示数据（跑完请用 `--purge` 清掉）。

★ 为什么留成正式脚本而不是一次性的：**旁证作业**那一段是可复用的方法。
  「按作业筛选」和「跨任务汇总」在只有一份作业时返回的数字完全一样，
  任何断言都区分不出来 —— 必须另造一份带标记的作业，才看得出筛选是否生效。
  V-63 就是这么发现的。

★★ 为什么需要这个脚本：

   开发库当前 `score_result` **0 条**（实测 2026-10-26），
   也就是说报告页的「错因分布 / 待核实线索」永远是空的。
   空态只能验证「页面不崩」，验证不了「两张表会不会被加在一起」
   —— 而那正是方案 B 唯一要守住的事。

★ 不碰任何既有机构：自建 `ZFTEST 错因演示`，按 id 精确删。
  （2026-10-23 的教训：脚本「按名字找机构 + 按机构批量删」删过真实日志。）

用法：

    造数并打印登录信息：
        python scripts/seed_errortag_demo.py
    清理：
        python scripts/seed_errortag_demo.py --purge
"""

from __future__ import annotations

import hashlib
import os
import sys
from datetime import timedelta
from decimal import Decimal

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_ENGINE", "postgres")
os.environ.setdefault("ZF_CACHE", "locmem")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.db import connection  # noqa: E402
from django.utils import timezone  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.analytics.models import (  # noqa: E402
    DiagnosisSnapshot,
    ErrorTagStat,
    ItemStat,
    KnowledgeMastery,
    QuestionErrorStat,
    QuestionStat,
)
from apps.analytics.services import recalc_error_tag_stats  # noqa: E402
from apps.assignment.models import Assignment  # noqa: E402
from apps.audit.models import AuditLog  # noqa: E402
from apps.billing.models import CreditAccount, CreditHold, CreditLedger  # noqa: E402
from apps.common.models import TaskRun  # noqa: E402
from apps.grading import error_tags  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.org.models import Classroom, Org, OrgType  # noqa: E402
from apps.paper.models import Paper, PaperItem  # noqa: E402
from apps.questionbank.models import Question, QuestionBank  # noqa: E402
from apps.response.models import Response, StudentTotalScore  # noqa: E402

ORG_NAME = "ZFTEST 错因演示"
TEACHER = "zf_demo_teacher"
PASSWORD = "demo123456"


def _raw(qs) -> int:
    n = qs.count()
    if n:
        qs._raw_delete(connection.alias)
    return n


def purge_org(o: Org) -> None:
    """按 id 精确清理（顺序照 `verify_error_tags.py` 的 purge_org）。"""
    _raw(ScoreResult.objects.for_org(o.id))
    _raw(Response.objects.for_org(o.id))
    for M in (QuestionErrorStat, ItemStat, QuestionStat, KnowledgeMastery,
              DiagnosisSnapshot, StudentTotalScore, ErrorTagStat):
        try:
            _raw(M.objects.for_org(o.id))
        except Exception as exc:  # noqa: BLE001
            print(f"  !! 清理 {M.__name__} 失败: {exc}")
    _raw(Assignment.objects.for_org(o.id))
    _raw(PaperItem.objects.for_org(o.id))
    _raw(Paper.objects.for_org(o.id))
    _raw(Question.objects.for_org(o.id))
    try:
        _raw(TaskRun.all_objects.filter(org_id=o.id))
    except Exception as exc:  # noqa: BLE001
        print(f"  !! 清理任务记录失败: {exc}")
    CreditHold.objects.filter(org_id=o.id).delete()
    CreditLedger.objects.filter(org_id=o.id).delete()
    CreditAccount.objects.filter(org_id=o.id).delete()
    AuditLog.objects.filter(org_id=o.id).delete()
    _raw(Classroom.objects.for_org(o.id))
    bank_qs = QuestionBank._base_manager.filter(org_id=o.id)
    if bank_qs.exists():
        bank_qs._raw_delete(connection.alias)
    for u in User._base_manager.filter(org_id=o.id):
        try:
            u.hard_delete()
        except Exception as exc:  # noqa: BLE001
            print(f"  !! 清理账户 {u.pk} 失败: {exc}")
    o2 = Org.objects.filter(pk=o.id).first()
    if o2:
        o2.hard_delete()


# ★ 先清残留：脚本要能重复跑，否则第二次撞用户名唯一约束
for _old in Org.objects.filter(name=ORG_NAME):
    print(f"清理上次残留机构 #{_old.id} …")
    purge_org(_old)

if "--purge" in sys.argv:
    print("已清理，退出。")
    raise SystemExit(0)

org = Org.objects.create(name=ORG_NAME, type=OrgType.SCHOOL)

teacher = User.objects.create_user(
    username=TEACHER, password=PASSWORD, role=Role.TEACHER, org=org,
    real_name="演示老师",
)
students = [
    User.objects.create_user(
        username=f"zf_demo_s{i}", password="x", role=Role.STUDENT, org=org,
        real_name=name,
    )
    for i, name in enumerate(["甲同学", "乙同学", "丙同学"], start=1)
]
classroom = Classroom.objects.create(
    org=org, name="演示班", grade="2025", academic_year="2025-2026",
    owner=teacher,
)

# 三道题：让「待核实」与「已确认」落在不同题目上，便于看表
QUESTIONS = [
    ("螺纹连接的自锁条件是（ ）", "SINGLE_CHOICE", "螺纹升角小于当量摩擦角"),
    ("平键连接传递转矩靠的是（ ）", "SINGLE_CHOICE", "键的侧面挤压"),
    ("带传动中，小带轮包角一般不小于（ ）度", "SINGLE_CHOICE", "120"),
]
paper = Paper.objects.create(
    org=org, subject="JXJC", title="错因演示卷", purpose="HOMEWORK")
items = []
for seq, (stem, qtype, answer) in enumerate(QUESTIONS, start=1):
    q = Question.objects.create(
        org=org, subject="JXJC", type=qtype,
        stem_html=f"<p>{stem}</p>", stem_text=stem,
        stem_hash=hashlib.sha256(stem.encode("utf-8")).hexdigest(),
        answer_text=answer,
        explanation_text="",
        created_by=teacher,
    )
    items.append(PaperItem.objects.create(
        org=org, paper=paper, question=q, seq=seq, score=Decimal("5"),
        snapshot_json={
            "stem_text": stem, "answer_text": answer, "type": qtype,
        },
    ))
assignment = Assignment.objects.create(
    org=org, paper=paper, classroom=classroom, title="错因演示卷",
    start_at=timezone.now(), end_at=timezone.now() + timedelta(days=30),
)


def make_score(stu, item, ans: str) -> ScoreResult:
    resp = Response.objects.create(
        org=org, assignment=assignment, student=stu, paper_item=item,
        source="ONLINE", answer_raw=ans, answer_normalized=ans,
        answer_json={"value": ans},
    )
    return ScoreResult.objects.create(
        org=org, assignment=assignment, student=stu, paper_item=item,
        response=resp, score=Decimal("0"), max_score=Decimal("5"),
        is_correct=False, method="AUTO", state="AUTO_GRADED",
    )


# ── 待核实线索（AI 判的，3 条，跨 3 个学生） ──
SRC_AI = error_tags.SOURCE_AI
pending = [
    (students[0], items[0], "B", "概念混淆", 0.82,
     "学生选「摩擦角」，把自锁条件与摩擦角概念混为一谈"),
    (students[1], items[1], "B", "审题失误", 0.55,
     "问的是传递转矩靠什么，学生答了键的类型"),
    (students[2], items[2], "110", "公式记错", 0.41,
     "包角公式记反，写成了 110 度"),
]
for stu, item, ans, tag, conf, note in pending:
    sr = make_score(stu, item, ans)
    sr.deduction_reasons = [
        error_tags.make_learning_tag(
            tag=tag, source=SRC_AI, confidence=conf, note=note)
    ]
    sr.save(update_fields=["deduction_reasons"])

# ── 已确认（老师认的，2 条，进正式统计） ──
SRC_TEACHER = error_tags.SOURCE_TEACHER
confirmed = [
    (students[0], items[1], "A", "概念混淆"),
    (students[1], items[0], "D", "单位缺失", "学生漏写单位"),
]
for stu, item, ans, tag, *rest in confirmed:
    sr = make_score(stu, item, ans)
    sr.deduction_reasons = [
        error_tags.make_learning_tag(
            tag=tag, source=SRC_TEACHER, note=(rest[0] if rest else ""))
    ]
    sr.save(update_fields=["deduction_reasons"])

# ── 旁证作业：**另一个作业**的错因 ──
# ★★ 为什么非要造它：
#   演示数据只有一份作业时，「按作业筛选」与「跨任务汇总」两种查法
#   返回的数字**完全一样** —— 前端把参数名写错（`assignment_id`
#   而不是 `scope_type`+`scope_id`）也断言不出来。
#   有了这份旁证，本次作业的表里只要出现「计算错误」就说明筛选失效了。
paper2 = Paper.objects.create(
    org=org, subject="JXJC", title="错因演示卷（旁证）", purpose="HOMEWORK")
item2 = PaperItem.objects.create(
    org=org, paper=paper2, question=items[0].question, seq=1,
    score=Decimal("5"), snapshot_json={"stem_text": QUESTIONS[0][0],
                                       "type": "SINGLE_CHOICE"},
)
assignment2 = Assignment.objects.create(
    org=org, paper=paper2, classroom=classroom, title="【旁证】别的作业",
    start_at=timezone.now(), end_at=timezone.now() + timedelta(days=30),
)
_resp2 = Response.objects.create(
    org=org, assignment=assignment2, student=students[0], paper_item=item2,
    source="ONLINE", answer_raw="A", answer_normalized="A",
    answer_json={"value": "A"},
)
_sr2 = ScoreResult.objects.create(
    org=org, assignment=assignment2, student=students[0], paper_item=item2,
    response=_resp2, score=Decimal("0"), max_score=Decimal("5"),
    is_correct=False, method="AUTO", state="AUTO_GRADED",
)
_sr2.deduction_reasons = [
    error_tags.make_learning_tag(tag="计算错误", source=SRC_TEACHER)
]
_sr2.save(update_fields=["deduction_reasons"])
recalc_error_tag_stats(org_id=org.id, assignment_id=assignment2.id)

# 重算正式统计（否则分布表还是空的）
recalc_error_tag_stats(org_id=org.id, assignment_id=assignment.id)

# 给老师一点积分，方便真机上点「让 AI 判一批」看提示
from apps.billing.services import grant_to_user  # noqa: E402

grant_to_user(org_id=org.id, user_id=teacher.id,
              amount=Decimal("50"), period="2026-10")

# ★ 把 id 落一份给前端验证脚本读：写死 id 会在下次重造后失效
#   （重造会先 purge 再建，id 必然变 —— 那样验证会「对着已删除的作业断言」）
try:
    import json

    with open(os.path.join(os.path.dirname(__file__), "..", ".cache",
                           "demo-ids.json"), "w", encoding="utf-8") as f:
        json.dump({"org_id": org.id, "assignment_id": assignment.id,
                   "teacher": TEACHER, "password": PASSWORD}, f)
except Exception as exc:  # noqa: BLE001
    print(f"  !! 写 demo-ids.json 失败: {exc}")

print("=" * 60)
print(f"机构      #{org.id} {ORG_NAME}")
print(f"作业      #{assignment.id}（前端路径 /assignments/{assignment.id}/analytics）")
print(f"登录账号  {TEACHER} / {PASSWORD}")
print(f"待核实    3 条（AI 判，未计入统计）")
print("已确认    2 条（进正式统计）")
print(f"旁证作业  #{assignment2.id}（含「计算错误」，本作业的表里**不该**出现它）")
print("=" * 60)
print("验证完执行：python scripts/seed_errortag_demo.py --purge")
