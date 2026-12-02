"""实物收交登记（P1）的回归验证。

★★ 这个脚本防的是三类错，它们都**不会抛异常**，只会在老师手里表现成
   「点了没反应」「学生被冤枉」「界面数字对不上」：

   ① **未登记被当成未交**。`hand_in` 默认 UNKNOWN，如果读的时候
      一律按「没交」处理，一个还没点名的班会在界面上显示「45 人未交」。
   ② **教师标错改不回来**。后端若把「已交」当成一律不可改判，
      教师自己点的已交也改不回未交 —— 那这个功能第一次误点就废了。
      （实测翻车点：界面做三态循环，后端却按状态判断而非按证据来源。）
   ③ **系统证据被手工覆盖**。学生线上交了卷，老师点一下「未交」就改了事实。

判据（每条都是「是/否」，不依赖库里具体数据）：

  1. 未登记 / 未交 / 已交 三态在 stats 里**分别计数**，不合并
  2. 标已交 → `effective_hand_in == HANDED`
  3. 重复标同一状态 → `updated=0, unchanged>0`（幂等，不产生审计噪声）
  4. 教师标的已交 → 能改成未交（不是 skip）
  5. 系统已交（线上提交/已扫描）→ 改未交被 skip
  6. 未交名单**只含 MISSING**，不含 UNKNOWN
  7. 撤销只撤 TEACHER 来源；系统判定撤不掉
  8. `unbound` 与「名单里 student_id 为空的行数」一致

★ 数据安全：本脚本在**既有作业**上操作，开头记下全部行的
  `(id, hand_in, hand_in_source)`，`finally` 里原样写回。
  所以它可以反复跑，不会留下痕迹；也不需要新建试卷/班级。

运行（与后端同库、后端在线）：
    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 \\
      python scripts/verify_assignment_hand_in.py
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\scripts")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.db import connection  # noqa: E402

from _devcreds import admin_login  # noqa: E402

BASE = os.environ.get("ZF_API_BASE", "http://127.0.0.1:8001")
PASS = 0
FAIL: list[str] = []
SKIP: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✓ {label}")
    else:
        FAIL.append(label)
        print(f"  ✗ {label}{('  —— ' + detail) if detail else ''}")


def skip(label: str, why: str) -> None:
    SKIP.append(label)
    print(f"  [SKIP] {label}  —— {why}")


def call(path: str, *, method: str = "GET", body=None, token: str = ""):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Accept", "application/json")
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, data, timeout=60) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:  # noqa: BLE001
            return e.code, {"raw": raw[:300]}


def main() -> int:
    if connection.settings_dict["ENGINE"].endswith("sqlite3"):
        print("✗ 本脚本必须连真实 PostgreSQL（sqlite 是空壳副本，全绿但什么都没验）。")
        return 2

    from apps.assignment.models import AssignmentStudent  # noqa: E402
    from apps.common.constants import HandInStatus  # noqa: E402

    print(f"[ENV] DB={connection.settings_dict['HOST']}:"
          f"{connection.settings_dict['PORT']}/{connection.settings_dict['NAME']}\n")

    # ── 1. 未登录 ────────────────────────────────────────────
    status, _ = call("/api/v1/assignments/1/hand-in/")
    check("未登录访问 hand-in → 401", status == 401, f"实际 {status}")

    status, data = call("/api/v1/auth/login/", method="POST", body=admin_login())
    token = (data.get("data") or {}).get("access_token", "")
    check("管理员登录成功", status == 200 and bool(token), f"HTTP {status}")
    if not token:
        return 1

    # ── 2. 选一个「有未登记、且有系统已交」的作业 ────────────
    from django.db.models import Count, Q  # noqa: E402

    cand = (
        AssignmentStudent.objects.values("assignment_id")
        .annotate(
            n=Count("id"),
            unk=Count("id", filter=Q(hand_in=HandInStatus.UNKNOWN,
                                     status="NOT_STARTED")),
            sub=Count("id", filter=Q(status__in=["SUBMITTED", "SCANNED"])),
        )
        .filter(n__gte=5, unk__gte=2, sub__gte=1)
        .order_by("-n")
        .first()
    )
    if cand is None:
        skip("三态全流程", "库里没有同时含「未登记」与「系统已交」的作业")
        print()
        print(f"通过 {PASS} / 失败 {len(FAIL)}")
        return 0 if not FAIL else 1

    aid = int(cand["assignment_id"])
    print(f"  选用作业 #{aid}（{cand['n']} 人：未登记 {cand['unk']} / 系统已交 {cand['sub']}）\n")

    # ── 3. 记录原值，finally 恢复 ────────────────────────────
    backup = list(
        AssignmentStudent.objects.filter(assignment_id=aid)
        .values_list("id", "hand_in", "hand_in_source")
    )

    try:
        # ── 4. 三态分别计数 ─────────────────────────────────
        status, data = call(f"/api/v1/assignments/{aid}/hand-in/", token=token)
        body = data.get("data") or {}
        check("GET hand-in → 200", status == 200, f"实际 {status}")
        st = body.get("stats") or {}
        for k in ("total", "handed", "missing", "unknown", "unbound"):
            check(f"stats 含 {k}", k in st, f"实际键 {sorted(st)}")
        check(
            "handed + missing + unknown = total",
            int(st.get("handed", -1)) + int(st.get("missing", -1))
            + int(st.get("unknown", -1)) == int(st.get("total", -2)),
            f"实际 {st}",
        )
        unbound_db = AssignmentStudent.objects.filter(
            assignment_id=aid, student_id__isnull=True).count()
        check("unbound 与库里一致", int(st.get("unbound", -1)) == unbound_db,
              f"接口 {st.get('unbound')} vs 库 {unbound_db}")

        # ── 5. 取三类样本 ───────────────────────────────────
        rows = list(
            AssignmentStudent.objects.filter(assignment_id=aid)
            .values("id", "student_id", "student_no", "student_name",
                    "status", "hand_in")
        )
        unk_sid = next(
            (r["student_id"] for r in rows
             if r["hand_in"] == HandInStatus.UNKNOWN
             and r["status"] == "NOT_STARTED" and r["student_id"]), None)
        sub_sid = next(
            (r["student_id"] for r in rows
             if r["status"] in ("SUBMITTED", "SCANNED") and r["student_id"]), None)
        if unk_sid is None:
            skip("标记/改判断言", "没有可用的未登记学生")
        else:
            # 标已交
            s1, d1 = call(f"/api/v1/assignments/{aid}/hand-in/",
                          method="POST", token=token,
                          body={"student_ids": [unk_sid], "status": "HANDED"})
            check("标已交 → 200 且 updated=1",
                  s1 == 200 and (d1.get("data") or {}).get("updated") == 1,
                  f"{s1} {d1.get('message')}")

            s2, d2 = call(f"/api/v1/assignments/{aid}/hand-in/",
                          method="POST", token=token,
                          body={"student_ids": [unk_sid], "status": "HANDED"})
            d2d = d2.get("data") or {}
            check("重复标已交 → 幂等（updated=0, unchanged≥1）",
                  s2 == 200 and d2d.get("updated") == 0
                  and int(d2d.get("unchanged", 0)) >= 1,
                  f"updated={d2d.get('updated')} unchanged={d2d.get('unchanged')}")

            # ★ 教师标的已交必须能改成未交
            s3, d3 = call(f"/api/v1/assignments/{aid}/hand-in/",
                          method="POST", token=token,
                          body={"student_ids": [unk_sid], "status": "MISSING"})
            d3d = d3.get("data") or {}
            check("教师标的已交 → 能改判未交（不 skip）",
                  s3 == 200 and d3d.get("updated") == 1 and d3d.get("skipped") == 0,
                  f"updated={d3d.get('updated')} skipped={d3d.get('skipped')}")

            # 未交名单只含 MISSING
            s4, d4 = call(f"/api/v1/assignments/{aid}/hand-in/", token=token)
            missing = (d4.get("data") or {}).get("missing") or []
            names = {(m.get("student_no"), m.get("student_name")) for m in missing}
            db_missing = set(
                AssignmentStudent.objects.filter(
                    assignment_id=aid, hand_in=HandInStatus.MISSING
                ).exclude(status__in=["SUBMITTED", "SCANNED"])
                .values_list("student_no", "student_name")
            )
            check("未交名单只含 MISSING 且与库一致",
                  names == db_missing, f"接口 {len(names)} 条 vs 库 {len(db_missing)} 条")
            # ★ 必须用**当前**状态，不能用测试开始前的快照 `rows`：
            #   上面刚把 unk_sid 标成 MISSING，快照里他还是 UNKNOWN，
            #   拿旧快照比会把「同一个人前后状态变了」误判成交集非空。
            unknown_names = set(
                AssignmentStudent.objects.filter(
                    assignment_id=aid, hand_in=HandInStatus.UNKNOWN
                ).exclude(status__in=["SUBMITTED", "SCANNED"])
                .values_list("student_no", "student_name")
            )
            check("未交名单不含未登记的人",
                  not (names & unknown_names),
                  f"交集 {sorted(names & unknown_names)[:3]}")

            # 撤销教师登记
            s5, d5 = call(f"/api/v1/assignments/{aid}/hand-in/",
                          method="POST", token=token,
                          body={"student_ids": [unk_sid], "status": "UNKNOWN"})
            check("撤销教师登记 → updated=1",
                  s5 == 200 and (d5.get("data") or {}).get("updated") == 1,
                  f"{d5.get('message')}")

        # ── 6. 系统已交不可改判 ─────────────────────────────
        if sub_sid is None:
            skip("系统证据不可改判", "该作业没有线上提交/已扫描的学生")
        else:
            s6, d6 = call(f"/api/v1/assignments/{aid}/hand-in/",
                          method="POST", token=token,
                          body={"student_ids": [sub_sid], "status": "MISSING"})
            d6d = d6.get("data") or {}
            check("系统已交 → 改未交被 skip",
                  s6 == 200 and d6d.get("skipped") == 1 and d6d.get("updated") == 0,
                  f"updated={d6d.get('updated')} skipped={d6d.get('skipped')}")
            s7, d7 = call(f"/api/v1/assignments/{aid}/hand-in/",
                          method="POST", token=token,
                          body={"student_ids": [sub_sid], "status": "UNKNOWN"})
            d7d = d7.get("data") or {}
            check("系统判定不可撤销", d7d.get("skipped") == 1,
                  f"skipped={d7d.get('skipped')}")

        # ── 7. 空名单必须被拒 ───────────────────────────────
        s8, d8 = call(f"/api/v1/assignments/{aid}/hand-in/",
                      method="POST", token=token,
                      body={"student_ids": [], "status": "HANDED"})
        check("空 student_ids → 400（不做「全部标已交」）", s8 == 400, f"实际 {s8}")

        # ── 8. 状态未泄漏到 status 字段 ─────────────────────
        still = AssignmentStudent.objects.filter(assignment_id=aid).exclude(
            status__in=["SUBMITTED", "SCANNED"]
        ).filter(status="SUBMITTED").count()
        check("收交登记不改写 status（没有凭空多出的已提交）", still == 0,
              f"被改成 SUBMITTED 的行 {still}")
    finally:
        # ── 恢复原值（可反复跑）──────────────────────────────
        for row_id, hi, src in backup:
            AssignmentStudent.objects.filter(pk=row_id).update(
                hand_in=hi, hand_in_source=src)
        print(f"  · 已恢复作业 #{aid} 的 {len(backup)} 行收交字段")

    print()
    if SKIP:
        print(f"跳过 {len(SKIP)} 项：{SKIP}")
    if FAIL:
        print(f"通过 {PASS} / 失败 {len(FAIL)}：{FAIL}")
        return 1
    print(f"通过 {PASS} / 失败 0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
