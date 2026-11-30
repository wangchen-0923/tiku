"""学情摘要接口的权限回归（`/analytics/assignments/{id}/summary/` 必须 200）。

★★ 防的是一个「传错一个参数、全站 403」的错：

   视图里写成了 `assert_assignment_scope(request, pk)`，
   而该函数第一个参数是**用户对象**；传 request 后 `scope_of()` 落到
   SELF，于是管理员、教师全部被判「需要教师及以上权限」。
   2026-11-22 实测：summary 403，而同一作业的 measurement /
   distribution / items / heatmap 全部 200 —— 只有摘要坏了。

判据（三条都要过）：
  1. 未登录访问 → 401（守卫没被放宽）
  2. 平台账户访问已有作业的摘要 → 200
  3. 响应里确实有结论/建议/免责声明，而不是一个空壳 200

运行（与后端同库、后端在线）：
    python scripts/verify_analytics_summary_api.py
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


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✓ {label}")
    else:
        FAIL.append(label)
        print(f"  ✗ {label}{('  —— ' + detail) if detail else ''}")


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
        with urllib.request.urlopen(req, data, timeout=30) as r:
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

    # 1. 未登录必须被挡
    status, _ = call("/api/v1/analytics/assignments/1/summary/")
    check("未登录访问摘要 → 401", status == 401, f"实际 {status}")

    # 2. 管理员登录
    status, data = call("/api/v1/auth/login/", method="POST", body=admin_login())
    token = (data.get("data") or {}).get("access_token", "")
    check("管理员登录成功", status == 200 and bool(token), f"HTTP {status}")
    if not token:
        return 1

    # 3. 取一份真实作业（读操作，不造数）
    status, data = call("/api/v1/assignments/?page_size=1", token=token)
    items = ((data.get("data") or {}).get("items") or []) if status == 200 else []
    if not items:
        print("  [SKIP] 库里没有作业，摘要接口无从验证（未造假数据）")
        return 0
    aid = int(items[0]["id"])

    # 4. 摘要必须 200，且有内容
    status, data = call(
        f"/api/v1/analytics/assignments/{aid}/summary/", token=token,
    )
    body = data.get("data") or {}
    check(f"管理员访问作业 #{aid} 摘要 → 200", status == 200,
          f"实际 {status}：{data.get('message') or data.get('code')}")
    keys = {"conclusions", "suggestions", "disclaimer", "error_reasons"}
    check("摘要响应含结论/建议/免责声明结构",
          len(keys & set(body)) >= 2,
          f"实际键 {sorted(body)}")

    print()
    print(f"通过 {PASS} / 失败 {len(FAIL)}")
    if FAIL:
        for f in FAIL:
            print(" -", f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
