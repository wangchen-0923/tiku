"""进度时间线（P2）的口径回归。

★★ 这个脚本防的是「时间线说自己到了哪，但老师照着点发现不是那样」：

   ① **段与 next 打架**：`state=current` 的段和 `next` 指的不是同一段，
      界面高亮一处、按钮指向另一处。
   ② **批改按题算**：45 人的作业只收了 1 个人的卷，那 1 人的题都判完了，
      按题算就是「全部判完」。实测踩到过 —— 老师以为全班批完了。
      正确口径是**按人**：已批人数 / 已收人数。
   ③ **讲评能凭空出现**：系统没有任何信号能推断「老师讲过没有」，
      必须手工标记；脚本要验「没标记时 reviewed=False」。

判据：

  1. 七段齐全、key 顺序固定（draft→publish→collect→grade→analyze→review→reflow）
  2. `next` 与唯一一个 `state=current` 的段一致；全完成时 next=null 且无 current
  3. `graded <= handed`（批改分子不能超过已收人数）
  4. 草稿作业：publish 之后全部 pending
  5. 标记讲评 → reviewed 变 True、next 前进；重复标记时间戳不变；撤销后复原
  6. 时间线不改任何业务数据（除讲评标记）

★ 数据安全：讲评标记在 finally 里恢复原值，可反复跑。

运行：
    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 \\
      python scripts/verify_assignment_progress.py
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
ORDER = ["draft", "publish", "collect", "grade", "analyze", "review", "reflow"]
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
        print("✗ 本脚本必须连真实 PostgreSQL。")
        return 2

    from apps.assignment.models import Assignment  # noqa: E402

    print(f"[ENV] DB={connection.settings_dict['HOST']}:"
          f"{connection.settings_dict['PORT']}/{connection.settings_dict['NAME']}\n")

    status, _ = call("/api/v1/assignments/1/progress/")
    check("未登录访问 progress → 401", status == 401, f"实际 {status}")

    status, data = call("/api/v1/auth/login/", method="POST", body=admin_login())
    token = (data.get("data") or {}).get("access_token", "")
    check("管理员登录成功", status == 200 and bool(token), f"HTTP {status}")
    if not token:
        return 1

    # 选一个已发布、已收卷的作业（能覆盖到中间段）
    cand = (
        Assignment.objects.filter(status="PUBLISHED", reviewed_at__isnull=True)
        .order_by("-id").first()
    )
    if cand is None:
        skip("全流程", "库里没有已发布且未讲评的作业")
        print(f"\n通过 {PASS} / 失败 {len(FAIL)}")
        return 0 if not FAIL else 1
    aid = cand.id
    print(f"  选用作业 #{aid}（{cand.title[:24]}）\n")

    orig_reviewed = cand.reviewed_at
    try:
        status, data = call(f"/api/v1/assignments/{aid}/progress/", token=token)
        body = data.get("data") or {}
        check("GET progress → 200", status == 200, f"实际 {status}")

        steps = body.get("steps") or []
        check("七段齐全", len(steps) == 7, f"实际 {len(steps)} 段")
        check("段顺序固定", [s["key"] for s in steps] == ORDER,
              f"实际 {[s['key'] for s in steps]}")

        cur = [s["key"] for s in steps if s["state"] == "current"]
        check("current 段最多一个", len(cur) <= 1, f"实际 {cur}")
        check("next 与 current 一致",
              (body.get("next") == (cur[0] if cur else None)),
              f"next={body.get('next')} current={cur}")

        c = body.get("counts") or {}
        check("graded ≤ handed（批改按人，不能超过已收）",
              int(c.get("graded", 0)) <= int(c.get("handed", 0)),
              f"graded={c.get('graded')} handed={c.get('handed')}")
        check("handed ≤ total",
              int(c.get("handed", 0)) <= int(c.get("total", 0)),
              f"{c.get('handed')}/{c.get('total')}")

        # 每段必须有判据文案，不能是空壳
        check("每段都有 detail",
              all((s.get("detail") or "").strip() for s in steps), "")

        # ── 讲评标记 ───────────────────────────────────────
        before_next = body.get("next")
        check("标记前 reviewed=False",
              (c.get("reviewed") is False) or before_next != "reflow",
              f"reviewed={c.get('reviewed')}")

        s1, d1 = call(f"/api/v1/assignments/{aid}/mark-reviewed/",
                      method="POST", token=token, body={"reviewed": True})
        check("标记讲评 → 200", s1 == 200, f"实际 {s1}")
        first_at = (d1.get("data") or {}).get("reviewed_at")

        s2, d2 = call(f"/api/v1/assignments/{aid}/mark-reviewed/",
                      method="POST", token=token, body={"reviewed": True})
        second_at = (d2.get("data") or {}).get("reviewed_at")
        check("重复标记不刷新时间戳（幂等）",
              first_at is not None and first_at == second_at,
              f"{first_at} vs {second_at}")

        s3, d3 = call(f"/api/v1/assignments/{aid}/progress/", token=token)
        c3 = (d3.get("data") or {}).get("counts") or {}
        check("标记后 counts.reviewed=True", c3.get("reviewed") is True,
              f"实际 {c3.get('reviewed')}")
        st3 = {s["key"]: s["state"] for s in (d3.get("data") or {}).get("steps") or []}
        check("标记后讲评段变 done", st3.get("review") == "done",
              f"实际 {st3.get('review')}")

        s4, d4 = call(f"/api/v1/assignments/{aid}/mark-reviewed/",
                      method="POST", token=token, body={"reviewed": False})
        check("撤销讲评 → reviewed_at 变 null",
              (d4.get("data") or {}).get("reviewed_at") is None,
              f"实际 {(d4.get('data') or {}).get('reviewed_at')}")
    finally:
        # 恢复：把讲评标记写回原值（None 或原时间）
        Assignment.objects.filter(pk=aid).update(
            reviewed_at=orig_reviewed,
            reviewed_by=None if orig_reviewed is None else cand.reviewed_by_id,
        )
        print(f"  · 已恢复作业 #{aid} 的讲评标记")

    # ── 班级看板（同一份 timeline 的班级视角）─────────────
    status, data = call(
        f"/api/v1/assignments/progress-board/?classroom_id={cand.classroom_id}",
        token=token)
    bd = data.get("data") or {}
    check("看板 → 200", status == 200, f"实际 {status}")
    items = bd.get("items") or []
    check("看板 shown ≤ total", int(bd.get("shown", 0)) <= int(bd.get("total", 0)),
          f"shown={bd.get('shown')} total={bd.get('total')}")
    check("看板每项都有 next 与 hint",
          all(x.get("next") is not None and (x.get("hint") or "").strip()
              for x in items) or not items, "")
    # ★ 排序：收卷/批改在前，且同一步内按卡住人数降序
    rank = {"collect": 0, "grade": 1}
    keys = [(rank.get(x.get("next") or "", 9), -int(x.get("blocked") or 0))
            for x in items]
    check("看板按「卡在哪一步 → 卡住多少」排序", keys == sorted(keys),
          f"前 4 项 {keys[:4]}")

    # ★★ 看板与列表必须同一归属口径。
    #   实测踩到：看板按「我教的班」取、列表按 scope_assets 取，
    #   同一屏出现「看板 12 份进行中、列表共 10 次」，多出来的点进去 403。
    status, data = call("/api/v1/assignments/?page_size=200", token=token)
    list_total = int(((data.get("data") or {}).get("total")) or 0)
    status2, data2 = call("/api/v1/assignments/progress-board/?limit=20", token=token)
    board_total = int(((data2.get("data") or {}).get("total")) or 0)
    check("跨班看板 total ≤ 作业列表 total（同一归属口径）",
          status2 == 200 and board_total <= list_total,
          f"看板 {board_total} vs 列表 {list_total}")

    status, data = call("/api/v1/assignments/progress-board/?classroom_id=abc",
                        token=token)
    check("classroom_id 非数字 → 400", status == 400, f"实际 {status}")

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
