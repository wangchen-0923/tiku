# -*- coding: utf-8 -*-
"""取图端点成本判据（P0-A）：一次取图必须是「几条只读 SQL」。

★★ 守的是什么
    `GET /assignments/{id}/review/items/{pid}/crop/` 是**中栏每换一个人就调一次**的
    端点。原实现为了拿一张图去跑 `review_students(page_size=500, ensure_crops=True)`：
    整份名单 + 切图 + 线上答案全算一遍，缺切图时还**逐个现生成**（每人一次
    整页图解码 + 裁剪 + 存库）。老师体感就是「点下一份要等」。

★ 为什么断言「SQL 条数 + 有无写库」而不是断言耗时
    耗时受机器负载、冷缓存影响，写进断言就是一条随机红的用例；
    「取一张图不该写库」是**结构性事实**，与性能强相关且稳定可判。
    耗时只打印，不判。

★ 只读活库（作业 3277），不造数、不改任何一行：这个端点现在本来就不写库，
  用真实数据反而更接近线上；一旦哪天它又开始写库，这条会立刻红。
"""
from __future__ import annotations

import os
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1", "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou", "ZF_DB_USER": "zhifou", "ZF_DB_PASSWORD": "zhifou",
    "ZF_REDIS_PORT": "16380",
}.items():
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402
from django.test.utils import CaptureQueriesContext  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

_db = settings.DATABASES["default"]
print(f"连库自检 {_db['HOST']}:{_db['PORT']}/{_db['NAME']}")
assert str(_db["PORT"]) == "15433", "端口不是 15433，拒绝继续"

from apps.accounts.models import Role, User  # noqa: E402
from apps.assignment.models import Assignment  # noqa: E402
from apps.grading.selectors import review_item_progress  # noqa: E402

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  [OK]   {name}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  [FAIL] {name}  —— {detail}")


ORG_ID = 1
ASSIGN_ID = 3277

a = Assignment.objects.for_org(ORG_ID).filter(pk=ASSIGN_ID).first()
if a is None:
    print(f"[SKIP] 作业 {ASSIGN_ID} 不存在，判据不适用（需要验收专用副本）")
    raise SystemExit(0)

items, overall = review_item_progress(ORG_ID, ASSIGN_ID)
item = next((i for i in items if i.get("type") == "FILL_BLANK"), None)
if item is None:
    print("[SKIP] 该卷没有填空题，取图判据不适用")
    raise SystemExit(0)
pid = item["paper_item_id"]

from apps.common.scoping import assert_assignment_scope  # noqa: E402
from apps.grading.selectors import reviewable_students  # noqa: E402

# ★ 必须挑一个**真的教这个班**的老师：`_AssignmentScopedView.initial()` 会拒
#   掉不教该班的教师（403）。随便挑第一个教师会拿到 403 + 0 条 SQL，
#   于是「不写库」「SQL 少」全绿 —— 假通过。所以这里用作用域函数自己筛。
teacher = None
candidates = list(User.objects.filter(org_id=ORG_ID, username="admin")[:1])
candidates += list(
    User.objects.filter(org_id=ORG_ID).exclude(username="admin").order_by("id")[:50])
for u in candidates:
    try:
        assert_assignment_scope(u, ASSIGN_ID)
    except Exception:  # noqa: BLE001 —— 不教这个班，换下一个
        continue
    teacher = u
    break
if teacher is None:
    print("[SKIP] 找不到教该班的教师账号，判据不适用")
    raise SystemExit(0)
print(f"  用教师 {teacher.id}({teacher.real_name or teacher.username}) 取数")

c = APIClient()
c.force_authenticate(user=teacher)

students = list(
    reviewable_students(ORG_ID, ASSIGN_ID).values_list("student_id", flat=True)[:8]
)
check("样本学生 ≥ 3 名", len(students) >= 3, f"{len(students)} 名")

url = f"/api/v1/grading/assignments/{ASSIGN_ID}/review/items/{pid}/crop/"

# ── 1 单次取图：SQL 条数与写库 ──
per_call: list[int] = []
writes: list[str] = []
codes: list[int] = []
times: list[float] = []
for sid in students:
    t0 = time.perf_counter()
    with CaptureQueriesContext(connection) as ctx:
        r = c.get(url, {"student_id": sid})
    times.append((time.perf_counter() - t0) * 1000)
    codes.append(r.status_code)
    per_call.append(len(ctx.captured_queries))
    for q in ctx.captured_queries:
        head = (q["sql"] or "").strip().split()[0].upper()
        if head in ("INSERT", "UPDATE", "DELETE"):
            writes.append(f"{head}: {(q['sql'] or '')[:80]}")

print("  每次取图 SQL 条数：" + ", ".join(str(n) for n in per_call))
print("  每次耗时(ms)：" + ", ".join(f"{t:.0f}" for t in times))
print(f"  返回码：{codes}")

check("每次取图都能返回（200 或 404）", all(code in (200, 404) for code in codes),
      str(codes))
check("★ 取图不写库（0 条 INSERT/UPDATE/DELETE）", not writes,
      "; ".join(writes[:3]) or "0 条")
check("★ 单次取图 SQL ≤ 6 条（原实现为整份名单 + 现生成切图）",
      bool(per_call) and max(per_call) <= 6,
      f"max={max(per_call) if per_call else '-'}")
check("★ 单次取图 SQL 条数与名单人数无关（取前 3 名与前 8 名一致）",
      len(set(per_call)) == 1, f"分布={sorted(set(per_call))}")

# ── 2 名单端点不带 ensure_crops 时也不该现生成 ──
list_url = (
    f"/api/v1/grading/assignments/{ASSIGN_ID}/review/items/{pid}/students/"
)
with CaptureQueriesContext(connection) as ctx2:
    r2 = c.get(list_url, {"filter": "all", "page": 1, "page_size": 50,
                          "ensure_crops": 0})
list_writes = [
    q["sql"] for q in ctx2.captured_queries
    if (q["sql"] or "").strip().split()[0].upper() in ("INSERT", "UPDATE", "DELETE")
]
check("名单端点可用", r2.status_code == 200, str(r2.status_code))
check("★ ensure_crops=0 时名单端点不写库（不现生成切图）", not list_writes,
      f"{len(list_writes)} 条写库")
print(f"  名单端点：{len(ctx2.captured_queries)} 条 SQL")

# ── 3 缺省会怎样（只打印，不判：默认值已改，用来说明回归面）──
with CaptureQueriesContext(connection) as ctx3:
    r3 = c.get(list_url, {"filter": "all", "page": 1, "page_size": 50})
default_writes = [
    q["sql"] for q in ctx3.captured_queries
    if (q["sql"] or "").strip().split()[0].upper() in ("INSERT", "UPDATE", "DELETE")
]
print(f"  [INFO] 不带 ensure_crops 参数时：{r3.status_code}，"
      f"{len(ctx3.captured_queries)} 条 SQL，{len(default_writes)} 条写库")

print()
print("=" * 66)
print(f"通过 {PASS} 项，失败 {FAIL} 项")
if FAIL:
    print("失败项：")
    for n in FAILED:
        print("  ·", n)
print("=" * 66)
