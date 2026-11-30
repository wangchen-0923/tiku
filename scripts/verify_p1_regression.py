# -*- coding: utf-8 -*-
"""P1 验收后的定向回归：只跑会被本轮改动碰到的脚本。

★ 本轮改动面：
  · `apps/grading/selectors.py`  —— 新增 `ai_adopted` 字段（读 `score_points`）
  · `apps/grading/services.py`   —— 建议/采纳/ensure_score_row（前几轮）
  · `apps/ai/*`                  —— 路由覆盖、temperature、双评
  · 前端 `AssignmentReviewView.vue` —— 纯展示，不进本回归

★ 全量 `scripts/run_verify_all.py` 太慢且要重跑一堆与本轮无关的东西；
  这里跑「与本轮改动有因果关系」的七个，跑完再按需全量。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = r"D:\tiku"
PY = sys.executable

#: ★★ 子进程环境必须显式给全，尤其 `ZF_DB_PORT`。
#:   缺了它 `settings/base.py` 落到默认 **5432**——本机另一个项目同名同密码的库，
#:   **能查能写、不报一个字**（PITFALLS 记过）。start.py 会设，独立脚本不会。
CHILD_ENV = {
    **os.environ,
    "PYTHONPATH": os.pathsep.join([r"D:\tiku\.devdeps", r"D:\tiku\server"]),
    "DJANGO_SETTINGS_MODULE": "zhifou.settings.local",
    "ZF_DB_HOST": "127.0.0.1",
    "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou",
    "ZF_DB_USER": "zhifou",
    "ZF_DB_PASSWORD": "zhifou",
    "ZF_REDIS_URL": "redis://127.0.0.1:16380/0",
    "ZF_CACHE": "locmem",
}

SCRIPTS = [
    "verify_ai_guardrails.py",
    "verify_subjective_suggest.py",
    "verify_answer_cluster.py",
    "verify_review_fixes.py",
    "verify_crop_vision_input.py",
    "verify_grading_services.py",
    "verify_grading_quality_loop.py",
]

#: 「N 通过 / M 失败」「PASS x / FAIL y」「共 N 项」都认
_NUM = r"(\d+)"


def run(name: str) -> tuple[str, int, str]:
    path = os.path.join(ROOT, "scripts", name)
    if not os.path.exists(path):
        return ("MISS", 127, "脚本不存在")
    proc = subprocess.run(
        [PY, path], cwd=ROOT, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=1800, env=CHILD_ENV,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    tail = "\n".join(
        [ln for ln in out.splitlines()
         if not ln.startswith("[") or "PASS" in ln or "FAIL" in ln][-6:])
    fails = len(re.findall(r"^\s*\[?FAIL\]?", out, re.M))
    status = "OK" if proc.returncode == 0 and fails == 0 else "FAIL"
    return (status, proc.returncode, tail)


def db_self_check() -> None:
    """跑之前先把「连的是哪个库」打出来。

    ★ 5432 上躺着一个同名同密码的库，连错端口**不报错**：脚本照样跑绿，
      结论全是别人的数据。所以这里不打印不罢休，端口不是 15433 直接退出。
    """
    os.environ.update({k: v for k, v in CHILD_ENV.items() if k.startswith("ZF_")})
    sys.path.insert(0, r"D:\tiku\.devdeps")
    sys.path.insert(0, r"D:\tiku\server")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
    import django  # noqa: PLC0415

    django.setup()
    from django.conf import settings  # noqa: PLC0415

    db = settings.DATABASES["default"]
    target = f"{db['HOST']}:{db['PORT']}/{db['NAME']}"
    print(f"[ENV] DB={target}  (期望 127.0.0.1:15433/zhifou)", flush=True)
    if str(db["PORT"]) != "15433":
        print("!! 端口不是 15433，可能连到另一个项目的同名库 —— 拒绝继续", flush=True)
        sys.exit(2)


def main() -> None:
    db_self_check()
    rows = []
    for name in SCRIPTS:
        print(f"\n{'=' * 60}\n>>> {name}", flush=True)
        status, code, tail = run(name)
        print(tail, flush=True)
        print(f"<<< {name}: {status} (exit={code})", flush=True)
        rows.append((name, status, code))

    print("\n" + "=" * 60)
    print("汇总")
    bad = [r for r in rows if r[1] != "OK"]
    for name, status, code in rows:
        print(f"  {status:4} {name} (exit={code})")
    print(f"\n{len(rows) - len(bad)}/{len(rows)} 通过")
    if bad:
        sys.exit(1)


if __name__ == "__main__":
    main()
