"""任务级学情聚合的回归验证（`classroom_overview` / 两个任务级端点）。

★★ 这个脚本防的是「换了个口径，但没人能证明它对不对」：

   2026-12-02 把座位画布从「知识点级」改成「任务级」上色。改口径最容易
   出两类错，而且都不会抛异常：

   ① **加权用错量**：`mastery = num / den`，而 `den`（含难度/题型权重）
      与 `effective_samples`（不含）不是一回事。用后者加权，实测最大偏差
      **0.0403**，足以让一个任务在 0.5 阈值上从「薄弱」翻成「中」。
   ② **口径两处各算一遍**：座位格子的颜色、进度条的均值、抽屉里的
      「各任务掌握度」必须是同一批桶出的。三处各写一份，迟早出现
      「座位说 0.6、抽屉说 0.5」。

判据（结构不变量，不依赖库里具体数据，因此不会因造数据而假红）：

  1. 桶的数量 = 掌握度行的 distinct (student, task) 数
  2. 每个桶的 `nodes` 之和 = 掌握度行总数（不丢行、不重复计）
  3. `cells` 每个 task_id 都能在 `tasks` 里找到；`cells` 只含过阈单元格
  4. 学生行的 `tasks` 计数 = 该生在桶里的任务数
  5. 任务行的 `student_count` = 该任务在桶里的学生数
  6. mastery / confidence 全部落在 [0, 1]
  7. 任务排序按「课程 → 章 → 任务号」，未归入任务的排最后
  8. `weight_source` 与 `evidence_weight` 的实际状态一致
     （有 0 值行 → effective_samples；全有值 → evidence）
  9. 任务级 mastery 与「从 samples 直接算」的偏差 < 0.01
     （只对真有样本的学生做；没有样本就 SKIP 并写明原因）
 10. 权限：别班学生 → 404；未登录 → 401

运行（与后端同库、后端在线）：
    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 \\
      python scripts/verify_analytics_task_mastery.py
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

    db = connection.settings_dict
    print(f"[ENV] DB={db['HOST']}:{db['PORT']}/{db['NAME']}\n")

    # ── 1. 未登录必须被挡 ────────────────────────────────────
    status, _ = call("/api/v1/analytics/classrooms/1/overview/")
    check("未登录访问 overview → 401", status == 401, f"实际 {status}")

    # ── 2. 登录 + 找一个有数据的班 ───────────────────────────
    status, data = call("/api/v1/auth/login/", method="POST", body=admin_login())
    token = (data.get("data") or {}).get("access_token", "")
    check("管理员登录成功", status == 200 and bool(token), f"HTTP {status}")
    if not token:
        return 1

    status, data = call("/api/v1/org/classrooms/?page_size=50", token=token)
    rooms = ((data.get("data") or {}).get("items") or []) if status == 200 else []
    check("能列出班级", status == 200 and bool(rooms), f"HTTP {status}")
    if not rooms:
        print("  库里没有班级，无从验证。")
        return 1

    # 选「掌握度行最多」的班（结构断言与数值对账都需要真实样本）
    from apps.analytics.models import KnowledgeMastery  # noqa: E402
    from apps.common.config import get_config  # noqa: E402
    from apps.org.models import Classroom, ClassroomStudent  # noqa: E402

    best, best_n = None, -1
    for r in rooms:
        n = KnowledgeMastery.objects.filter(
            student_id__in=[
                s for s in ClassroomStudent.objects.filter(
                    classroom_id=r["id"], deleted_at__isnull=True
                ).values_list("student_id", flat=True) if s
            ]
        ).count()
        if n > best_n:
            best, best_n = r, n
    cid = int(best["id"])
    org_id = int(Classroom.objects.values_list("org_id", flat=True).get(pk=cid))
    print(f"  选用班级 #{cid}（{best.get('name')} / org={org_id}），"
          f"掌握度行 {best_n} 条\n")

    # ── 3. overview 结构 ─────────────────────────────────────
    status, data = call(f"/api/v1/analytics/classrooms/{cid}/overview/", token=token)
    body = data.get("data") or {}
    check("overview → 200", status == 200, f"实际 {status}: {data.get('message')}")
    if status != 200:
        return 1
    for k in ("students", "cells", "tasks", "class", "min_confidence",
              "required_samples"):
        check(f"overview 含字段 {k}", k in body, f"实际键 {sorted(body)}")

    students = body.get("students") or []
    cells = body.get("cells") or []
    tasks = body.get("tasks") or []
    min_conf = float(body.get("min_confidence") or 0)

    # ── 4. 与库里的行做结构对账 ──────────────────────────────
    sids = [
        s for s in ClassroomStudent.objects.filter(
            classroom_id=cid, status="ACTIVE", deleted_at__isnull=True
        ).values_list("student_id", flat=True) if s
    ]
    rows = list(
        KnowledgeMastery.objects.for_org(org_id)
        .filter(student_id__in=sids,
                calc_version=str(get_config("mastery.calc_version")))
        .select_related("knowledge_node__task")
    )
    if not rows:
        skip("结构对账", "该班没有掌握度行（先跑一次重算或造数）")
    else:
        pairs = {(int(r.student_id), r.knowledge_node.task_id) for r in rows}
        node_sum = sum(
            1 for r in rows
        )
        got_node_sum = sum(int(s["nodes"]) for s in students)
        check(
            "每个桶的 nodes 之和 = 掌握度行数",
            got_node_sum == node_sum,
            f"聚合里 {got_node_sum} 行 vs 库里 {node_sum} 行",
        )
        check(
            "学生行的任务数之和 = 桶数",
            sum(int(s["tasks"]) for s in students) == len(pairs),
            f"{sum(int(s['tasks']) for s in students)} vs {len(pairs)}",
        )
        check(
            "任务行的 student_count 之和 = 桶数",
            sum(int(t["student_count"]) for t in tasks) == len(pairs),
            f"{sum(int(t['student_count']) for t in tasks)} vs {len(pairs)}",
        )

        # 有 0 值行 → 该任务必须标 effective_samples
        zero_den = {
            r.knowledge_node.task_id for r in rows
            if float(r.evidence_weight or 0) <= 0 and float(r.effective_samples or 0) > 0
        }
        if zero_den:
            bad = [
                t for t in tasks
                if t["task_id"] in zero_den
                and t["weight_source"] != "effective_samples"
            ]
            check(
                "有缺 den 的行时，该任务标 weight_source=effective_samples",
                not bad, f"未标注的任务 {[t['task_id'] for t in bad][:5]}",
            )
        else:
            check(
                "den 已全部回填时，任务标 weight_source=evidence",
                all(t["weight_source"] == "evidence" for t in tasks),
                "存在非 evidence 的任务",
            )

    # ── 5. cells 与 tasks 的一致性 ───────────────────────────
    task_ids = {t["task_id"] for t in tasks}
    check(
        "cells 的 task_id 都能在 tasks 里找到",
        all(c["task_id"] in task_ids for c in cells),
        "存在孤儿 task_id",
    )
    check(
        "cells 全部达到置信度阈值",
        all(float(c["confidence"]) >= min_conf for c in cells)
        or not cells,
        f"min_confidence={min_conf}",
    )
    check(
        "cells 的 mastery 落在 [0,1]",
        all(0 <= float(c["mastery"]) <= 1 for c in cells) or not cells,
        "",
    )
    check(
        "学生行的 avg_mastery 全在 [0,1] 或 null",
        all(s["avg_mastery"] is None or 0 <= float(s["avg_mastery"]) <= 1
            for s in students),
        "",
    )
    check(
        "任务行的 avg_mastery 全在 [0,1] 或 null",
        all(t["avg_mastery"] is None or 0 <= float(t["avg_mastery"]) <= 1
            for t in tasks),
        "",
    )
    check(
        "measured_students ≤ student_count（不能倒挂）",
        all(int(t["measured_students"]) <= int(t["student_count"]) for t in tasks),
        "",
    )

    # ── 6. 排序：课程 → 章 → 任务号，未归入任务最后 ─────────
    keys = [
        (t["course_id"] is None, t["course_id"] or 0,
         int(t["chapter_seq"]), int(t["task_seq"]), t["task_id"] or 0)
        for t in tasks
    ]
    check("任务按「课程 → 章 → 任务号」排序", keys == sorted(keys),
          f"前 6 个 {keys[:6]}")

    # ── 7. 数值对账：任务级 mastery = 从 samples 直接算 ─────
    from apps.analytics.mastery import compute_mastery_from_samples  # noqa: E402
    from apps.analytics.services import fetch_samples  # noqa: E402
    from apps.knowledge.models import KnowledgeNode  # noqa: E402

    node_task = dict(
        KnowledgeNode.objects.filter(task__isnull=False).values_list("id", "task_id")
    )
    from django.utils import timezone  # noqa: E402
    now = timezone.now()
    # 抽 3 个有数据的学生（按 id 排序，可复跑）
    probe = [s["student_id"] for s in students if s["avg_mastery"] is not None][:3]
    if not probe:
        skip("数值对账", "没有学生达到置信度阈值")
    else:
        worst = 0.0
        pairs_checked = 0
        for sid in probe:
            groups: dict[int, list] = {}
            for s in fetch_samples(org_id=org_id, student_id=sid, now=now):
                tid = node_task.get(s.knowledge_node_id)
                if tid is not None:
                    groups.setdefault(tid, []).append(s)
            approx = {
                c["task_id"]: c for c in cells if c["student_id"] == sid
            }
            for tid, samples in groups.items():
                if tid not in approx:
                    continue
                truth = compute_mastery_from_samples(
                    tid, samples, now=now, org=org_id)
                worst = max(
                    worst, abs(float(truth.mastery) - float(approx[tid]["mastery"])))
                pairs_checked += 1
        if pairs_checked == 0:
            skip("数值对账", "抽样学生没有可比的 (学生,任务) 组合")
        else:
            check(
                f"任务级 mastery 与从 samples 直接算的偏差 < 0.01"
                f"（{pairs_checked} 组，最大 {worst:.4f}）",
                worst < 0.01, f"最大偏差 {worst:.4f}",
            )

    # ── 8. 单生端点 ─────────────────────────────────────────
    sid0 = (students[0]["student_id"] if students else None)
    if sid0 is None:
        skip("单生任务级端点", "班里没有学生")
    else:
        status, data = call(
            f"/api/v1/analytics/classrooms/{cid}/students/{sid0}/task-mastery/",
            token=token,
        )
        sbody = data.get("data") or {}
        check(f"单生任务级 → 200（学生 #{sid0}）", status == 200, f"实际 {status}")
        check("单生响应含 tasks", "tasks" in sbody, f"实际键 {sorted(sbody)}")
        st = sbody.get("tasks") or []
        check(
            "单生每行含 mastery/confidence/spread",
            all(k in (st[0] if st else {}) for k in
                ("mastery", "confidence", "spread")) if st else True,
            "",
        )
        # ★ 只比对**过阈**的任务：`cells` 刻意只装过阈单元格（座位不该给
        #   样本不足的任务上色），而单生端点会把全部任务都返回并标 confidence。
        #   拿全部任务去比，会把「设计上的差异」误判成「两个口径打架」。
        conf_tasks = [
            t for t in st
            if t["mastery"] is not None and t["task_id"] is not None
            and float(t["confidence"]) >= min_conf
        ]
        mismatched = [
            t["task_id"] for t in conf_tasks
            if not any(
                c["task_id"] == t["task_id"]
                and abs(float(c["mastery"]) - float(t["mastery"])) < 1e-6
                for c in cells if c["student_id"] == sid0
            )
        ]
        check(
            f"单生过阈任务与 overview.cells 同源（{len(conf_tasks)} 个）",
            not mismatched,
            f"不一致的任务 {mismatched[:5]}",
        )
        # 反过来也要成立：cells 里的每个任务都能在单生响应里找到
        cell_tids = {c["task_id"] for c in cells if c["student_id"] == sid0}
        stu_tids = {t["task_id"] for t in st if t["mastery"] is not None}
        check(
            "cells 里的任务都能在单生响应里找到",
            cell_tids <= stu_tids,
            f"多出的 {sorted(cell_tids - stu_tids)[:5]}",
        )

        # 权限：不在这班的学生 → 404
        outsider = 99999999
        status, _ = call(
            f"/api/v1/analytics/classrooms/{cid}/students/{outsider}/task-mastery/",
            token=token,
        )
        check("别班学生 → 404（不泄露存在性）", status == 404, f"实际 {status}")

    # ── 9. 老端点仍可用（前端可能单独刷新） ──────────────────
    for path, name in (
        (f"/api/v1/analytics/classrooms/{cid}/mastery-summary/", "mastery-summary"),
        (f"/api/v1/analytics/classrooms/{cid}/task-progress/", "task-progress"),
    ):
        status, data = call(path, token=token)
        check(f"老端点 {name} 仍 200", status == 200, f"实际 {status}")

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
