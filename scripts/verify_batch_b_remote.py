"""批次 B · 服务器侧接口验收（只读，不改数据）。

与 `verify_batch_b_assets.py` 的区别：
  · 那份跑在**本地库**上，可以自建数据、跑完回滚；
  · 这份只打 HTTP，用于**部署后**确认服务器上的真实状态：
    回填对不对、权限边界守没守住、公共库的计数是不是真数。

★ 为什么部署后还要单独跑一遍：本地库与服务器库的**数据形状不同**
  （服务器上每位教师的资产都可能是 0，本地有挂载出来的副本）。
  很多「本地绿、线上错」是这一类：列表空的时候不会报错，
  空列表 + 403 看上去都像「没数据」。

用法：
    python scripts/verify_batch_b_remote.py \
        --base http://127.0.0.1:18080 \
        --tokens D:/tiku/.cache/batch_b_tokens_server.json

  `--tokens` 由容器内的 `scripts/_server_probe_b.py` 生成（三种角色的 token）。
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

PASS = 0
FAIL: list[str] = []
SKIP: list[str] = []
BASE = ""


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
    print(f"  [SKIP] {label} —— {why}")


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
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:18080")
    ap.add_argument("--tokens", default="D:/tiku/.cache/batch_b_tokens_server.json")
    args = ap.parse_args()
    BASE = args.base.rstrip("/")
    tok = json.load(open(args.tokens, encoding="utf-8"))

    print(f"目标：{BASE}\n")

    # ── 1. 权限边界 ──
    print("[一] 资产页权限边界")
    st, _ = call("/api/v1/admin/assets/teachers/")
    check("未登录 → 401", st == 401, f"实际 {st}")

    if tok.get("teacher"):
        st, body = call("/api/v1/admin/assets/teachers/", token=tok["teacher"])
        check("教师 → 403（资产页只给平台账户）", st == 403,
              f"实际 {st}：{body.get('code')}")
    else:
        skip("教师 → 403", "tokens 文件里没有教师 token")

    admin_tok = tok.get("admin") or ""
    st, body = call("/api/v1/admin/assets/teachers/", token=admin_tok)
    items = (body.get("data") or {}).get("items") or []
    check("平台账户 → 200", st == 200, f"实际 {st}")
    if not items:
        skip("计数非 null / 与列表同源", "服务器上没有教师账号")

    # ★ 五个计数都不该是 null（Subquery 无行时返 NULL 的坑）
    nulls = [r["username"] for r in items
             if any(r.get(k) is None for k in (
                 "question_count", "paper_count", "assignment_count",
                 "course_count", "classroom_count"))]
    check("每行五个计数都不是 null", not nulls, f"为 null：{nulls[:5]}")

    if items:
        t0 = items[0]
        st, body = call(
            f"/api/v1/admin/assets/teachers/{t0['id']}/courses/", token=admin_tok)
        course_items = (body.get("data") or {}).get("items") or []
        check(f"「{t0['username']}」课程计数 == 课程列表条数",
              len(course_items) == t0["course_count"],
              f"列表 {t0['course_count']} / 明细 {len(course_items)}")

        st, body = call(
            f"/api/v1/admin/assets/teachers/{t0['id']}/questions/?page_size=1",
            token=admin_tok)
        total = (body.get("data") or {}).get("total")
        check(f"「{t0['username']}」题目计数 == 题目接口 total",
              total == t0["question_count"],
              f"列表 {t0['question_count']} / 明细 {total}")

        st, body = call(f"/api/v1/admin/assets/teachers/{t0['id']}/",
                        token=admin_tok)
        data = body.get("data") or {}
        check("单教师汇总 readonly=true", data.get("readonly") is True, str(data))

    # 只允许教师：拿管理员自己的 id 去问，必须 404
    st, _ = call("/api/v1/admin/assets/teachers/1/", token=admin_tok)
    check("指向管理员账号 → 404（只允许教师）", st == 404, f"实际 {st}")

    st, _ = call("/api/v1/admin/assets/teachers/", method="POST",
                 body={"x": 1}, token=admin_tok)
    check("资产列表不接受 POST → 405（只读）", st == 405, f"实际 {st}")

    if tok.get("sysadmin"):
        st, body = call("/api/v1/admin/assets/teachers/", token=tok["sysadmin"])
        check("系统管理员（无机构）→ 403", st == 403,
              f"实际 {st}：{body.get('code')}")
    else:
        skip("系统管理员 → 403", "tokens 文件里没有 sysadmin token")

    # ── 2. 公共课程库（回填与计数）──
    print("\n[二] 公共课程库")
    st, body = call("/api/v1/knowledge/public-courses/", token=admin_tok)
    data = body.get("data") or {}
    pubs = data.get("items") or []
    check("公共课程库 → 200 且非空", st == 200 and bool(pubs), f"实际 {st}，{len(pubs)} 门")
    if pubs:
        bad = [p["name"] for p in pubs
               if not (p.get("chapters") and p.get("tasks") and p.get("nodes"))]
        check("每门公共课都带树形计数（章/任务/知识点都 > 0）", not bad, f"为 0 的：{bad}")
        check("每门公共课都有维护人（created_by 回填成功）",
              all(p.get("creator_name") for p in pubs),
              str([p.get("creator_name") for p in pubs]))
        check("公共课 kind=PUBLIC / review=APPROVED",
              all(p.get("kind") == "PUBLIC"
                  and p.get("review_status") == "APPROVED" for p in pubs),
              str([(p.get("kind"), p.get("review_status")) for p in pubs]))

    if tok.get("teacher"):
        st, _ = call("/api/v1/knowledge/public-courses/", token=tok["teacher"])
        check("教师也能读公共课程库 → 200", st == 200, f"实际 {st}")

    # ── 3. 我的课程（教师自己的树）──
    print("\n[三] 教师自己的课程")
    if tok.get("teacher"):
        st, body = call("/api/v1/knowledge/courses/", token=tok["teacher"])
        mine = (body.get("data") or {}).get("items")
        check("教师课程列表 → 200（可以是空列表）",
              st == 200 and mine is not None, f"实际 {st}")
        if isinstance(mine, list):
            print(f"    该教师名下课程数：{len(mine)}")
        # 教师不能改公共课
        if pubs:
            pid = pubs[0]["id"]
            st, _ = call(f"/api/v1/knowledge/courses/{pid}/", method="PATCH",
                         body={"name": "不该改得动"}, token=tok["teacher"])
            check("教师 PATCH 公共课 → 403", st == 403, f"实际 {st}")
    else:
        skip("教师课程列表 / PATCH 公共课", "没有教师 token")

    print()
    print(f"通过 {PASS} / 失败 {len(FAIL)} / 跳过 {len(SKIP)}")
    for f in FAIL:
        print(" - 失败：", f)
    for s in SKIP:
        print(" - 跳过：", s)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
