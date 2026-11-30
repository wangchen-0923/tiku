#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""手机真机测试用：一条命令起 https 隧道，并把「能不能用」当场验掉。

为什么需要它
------------
手机浏览器只在 **secure context** 开放 `getUserMedia`：

    https://<任意域名>       ✅
    http://localhost        ✅（仅本机）
    http://192.168.x.x:5173 ❌ 拿不到摄像头

所以「老师举手机自动采集答题卡」这条路，在开发期必须先有一个 https 地址。
隧道是**本机出站**连接（cloudflared 主动连 Cloudflare，目标是 127.0.0.1:5173），
不需要公网 IP、不需要端口映射、不需要放开 `VITE_DEV_HOST=0.0.0.0`。

但只起隧道还不够，Vite ≥5.4.12 会校验 Host：

    Blocked request. This host ("xxx.trycloudflare.com") is not allowed.

隧道域名每次随机 ⇒ 必须让 `web/.env.local` 里有

    VITE_ALLOWED_HOSTS=.trycloudflare.com

本脚本启动后会顺手把这条前提检出来（`/health/` 403 就是它）。

用法
----
    python scripts/start_tunnel.py                # 起隧道 + 三条自检
    python scripts/start_tunnel.py --port 5173    # 指定前端端口
    python scripts/start_tunnel.py --no-check     # 只起，不自检

关掉：Ctrl+C（脚本会把 cloudflared 一起结束）。

固定地址（长期）
----------------
quick tunnel 免账号，但地址随机、无可用性保证。要固定地址：

    cloudflared tunnel login
    cloudflared tunnel create zhifou-dev
    cloudflared tunnel route dns zhifou-dev dev.example.com
    cloudflared tunnel run zhifou-dev

生产环境直接上正式域名 + nginx 反代，`/api` 相对路径写法与开发一致。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")


def find_cloudflared() -> str:
    """按「显式指定 → 仓库内 .tools → PATH」的顺序找可执行文件。"""
    env = os.environ.get("CLOUDFLARED", "").strip()
    if env and Path(env).exists():
        return env
    local = ROOT / ".tools" / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    if local.exists():
        return str(local)
    found = shutil.which("cloudflared")
    if found:
        return found
    sys.exit(
        "找不到 cloudflared。三条取件办法：\n"
        "  1) 能上 GitHub 的机器下载后放到 " + str(local) + "\n"
        "     https://github.com/cloudflare/cloudflared/releases/"
        "latest/download/cloudflared-windows-amd64.exe\n"
        "  2) winget install Cloudflare.cloudflared\n"
        "  3) 本机实测 GitHub 不通、npm 源通：\n"
        "     curl -sL -o cf.tgz https://registry.npmjs.org/"
        "@botharness/cloudflared-win32-x64/-/cloudflared-win32-x64-1.7.0.tgz\n"
        "     tar -xzf cf.tgz && cp package/bin/cloudflared.exe .tools/\n"
    )


def wait_for_url(proc: subprocess.Popen, timeout: float = 75.0) -> str:
    """从 cloudflared 的输出里抓 https 地址。

    ★ 必须**边读边等**：cloudflared 把地址打在 stderr，抓到之前的日志
      也要吞掉，否则管道写满后子进程会卡住（Windows 上表现为「一直不提
      示地址、CPU 0%」）。
    """
    stream = proc.stdout or proc.stderr
    if stream is None:  # pragma: no cover - 防御性
        sys.exit("cloudflared 没有可读输出，无法解析隧道地址")
    deadline = time.time() + timeout
    seen: list[str] = []
    while time.time() < deadline:
        line = stream.readline()
        if not line:
            if proc.poll() is not None:
                sys.exit("cloudflared 已退出，最后输出：\n" + "".join(seen[-15:]))
            continue
        seen.append(line)
        m = URL_RE.search(line)
        if m:
            return m.group(0)
    sys.exit("等隧道地址超时，最后输出：\n" + "".join(seen[-15:]))


def probe(url: str, path: str, timeout: float = 25.0) -> tuple[int, str]:
    req = urllib.request.Request(url + path, headers={"User-Agent": "zf-tunnel-check"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(4000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(2000).decode("utf-8", "replace")
    except Exception as e:  # 网络层失败
        return 0, f"{type(e).__name__}: {e}"


def probe_until(url: str, path: str, want: int = 200, budget: float = 120.0) -> tuple[int, str]:
    """等到「真的能访问」为止。

    ★★ cloudflared 打出地址的一瞬间连接器**还没注册**，此刻访问必得 502
       （`Tunnel connection failed: 502 Bad Gateway`）。实测首次可用要 5–20 秒，
       手机热点/弱网下**测到过 90 秒**（2026-11-21 17:59 那次）。
       脚本若拿到地址就立刻自检，会稳定报「自检未全过」——而隧道其实没问题，
       老师照着这句话去排查，方向全是错的。所以这里必须轮询，且预算要够宽。
    """
    deadline = time.time() + budget
    code, body = 0, ""
    while time.time() < deadline:
        code, body = probe(url, path)
        if code == want:
            return code, body
        # 403 是 Host 白名单问题，等下去也不会变，早退早提示
        if code == 403 and "not allowed" in body:
            return code, body
        time.sleep(3)
    return code, body


def self_check(url: str) -> bool:
    """三条判据：页面 / 后端 / 采集页。

    ★ 只验「本机 127.0.0.1 通」毫无意义 —— 隧道的价值全在 Host 那一关，
      必须真的从公网地址打回来。
    """
    print("\n── 自检（从公网地址打回本机；连接器注册要 5–90s，慢慢等）──")
    ok = True

    code, body = probe_until(url, "/health/")
    healthy = code == 200 and '"status": "ok"' in body
    print(f"  [{'OK' if healthy else '!!'}] /health/  {code}  " + (
        json.loads(body).get("service", "") if healthy else body[:120].replace("\n", " ")
    ))
    if code == 403 and "not allowed" in body:
        print("       ↑ Host 被 Vite 拦了：确认 web/.env.local 有 "
              "VITE_ALLOWED_HOSTS=.trycloudflare.com 并重启前端")
    ok = ok and healthy

    code, _ = probe_until(url, "/", budget=40.0)
    print(f"  [{'OK' if code == 200 else '!!'}] /          {code}")
    ok = ok and code == 200

    code, _ = probe_until(url, "/c/probe", budget=40.0)
    print(f"  [{'OK' if code == 200 else '!!'}] /c/采集页  {code}  （200 = 页面能出，不是白屏）")
    ok = ok and code == 200

    return ok


def main() -> int:
    # ★ 输出走管道时 Python 默认**块缓冲**：实测被重定向时整整 2 分钟一个字节都不出，
    #   看起来像「卡在等隧道地址」，其实早就在跑。改成行缓冲。
    try:
        sys.stdout.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
    except Exception:  # pragma: no cover
        pass

    ap = argparse.ArgumentParser(description="起 Cloudflare quick tunnel 供手机测试采集")
    ap.add_argument("--port", type=int, default=5173, help="前端 dev server 端口，默认 5173")
    ap.add_argument("--protocol", default="http2", choices=["http2", "quic"],
                    help="学校网常封 UDP 7844，默认走 TCP 443 的 http2")
    ap.add_argument("--no-check", action="store_true", help="跳过自检")
    args = ap.parse_args()

    exe = find_cloudflared()
    cmd = [exe, "tunnel", "--url", f"http://127.0.0.1:{args.port}",
           "--protocol", args.protocol, "--no-autoupdate"]
    print("启动：" + " ".join(cmd))
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )

    try:
        url = wait_for_url(proc)
        print(f"\n★ 隧道地址：{url}")

        if not args.no_check and not self_check(url):
            print("\n自检未全过 —— 先按上面的提示修，再拿手机扫。")
        else:
            print(
                "\n接下来（顺序别反）：\n"
                f"  1. 电脑浏览器用 {url} 打开系统（★ 必须用它，"
                "用 localhost 开的话二维码里编的就是 localhost）\n"
                "  2. 登录 → 扫描阅卷 → 选批次 → 「用手机拍」\n"
                "  3. 手机扫那个二维码（可用 4G，不必同一个 WiFi）\n"
                "  4. 对准答题卡四角，稳住约 0.3 秒自动拍\n"
                "\n按 Ctrl+C 结束隧道。"
            )

        # 保持前台：把 cloudflared 的日志继续转出来，Ctrl+C 时一起退
        for line in proc.stdout:  # type: ignore[union-attr]
            if "ERR" in line or "WRN" in line:
                print("  " + line.rstrip()[:180])
    except KeyboardInterrupt:
        print("\n结束隧道…")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
