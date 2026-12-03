#!/usr/bin/env python3
"""知否 · 本地开发一键启动（跨平台主控脚本）

════════════════════════════════════════════════════════════════════
 怎么用
════════════════════════════════════════════════════════════════════
    Windows           双击 start.bat
    macOS / Linux     ./start.sh
    任意平台          python start.py [选项]

 选项
    --check-only      只做环境检查，不启动任何服务（排障首选）
    --no-migrate      跳过数据库迁移
    --no-db           数据库/Redis 没起时只报错，不自动拉容器
    --backend-only    只启动后端（8001）
    --frontend-only   只启动前端（5173）
    --restart         端口被占用时先结束占用进程再启动（★ 改完后端代码必须用这个）
    --verify          启动成功后执行 scripts/check_env.py --require-postgres
    -h, --help        显示帮助

════════════════════════════════════════════════════════════════════
 它按什么顺序做事（顺序固定，失败即停）
════════════════════════════════════════════════════════════════════
    1. 项目结构         server/manage.py、web/package.json
    2. Python 解释器    必须是 3.12（理由见下）
    3. 依赖扩展         .devdeps + _cffi_backend（argon2 依赖）
    4. PostgreSQL/Redis 15433 / 16380，没起则用 compose 拉起
    5. 服务端口         8001 / 5173 是否真的可用（connect + bind 双判据）
    6. 前端工具链       node / pnpm / node_modules（缺则 pnpm install）
    7. 迁移 + 启动      后端 → 等 /health/ → 前端 → 等 5173
    8. 汇总             打印地址、日志位置；Ctrl+C 同时停止两端

════════════════════════════════════════════════════════════════════
 两条必须遵守的判据（都是踩过的坑，别改成"更聪明"的写法）
════════════════════════════════════════════════════════════════════
 ★ 解释器必须是 3.12
   `.devdeps` 里的二进制扩展按 cp312 编译（_cffi_backend / PIL / cv2）。
   用 3.13/3.14 加载会全部失败，现象是「argon2/PIL/cv2 全缺」+ 登录 500，
   看着像环境坏了，其实是解释器选错了。

 ★ 端口"空闲"不能只看 connect
   Windows 有预留端口段，connect 探不通但 bind 会抛 EACCES。
   只判 connect 会得到"端口可用"，然后启动瞬间失败。所以两者都要探。

════════════════════════════════════════════════════════════════════
 约定来源（本脚本不另立一套默认值）
════════════════════════════════════════════════════════════════════
   部署与端口     deploy/README.md、deploy/compose.db.yml
   环境变量       server/zhifou/settings/base.py、local.py
   启动后验收     scripts/check_env.py --require-postgres
"""

from __future__ import annotations

import argparse
import atexit
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

# ★ Windows 控制台默认 GBK，直接 print 中文/符号会 UnicodeEncodeError。
#   放在最前面，任何输出之前生效。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
except Exception:  # pragma: no cover
    pass

ROOT = Path(__file__).resolve().parent
SERVER = ROOT / "server"
WEB = ROOT / "web"
DEPS = ROOT / ".devdeps"
LOGDIR = ROOT / "artifacts" / "logs"
COMPOSE_FILE = ROOT / "deploy" / "compose.db.yml"

DB_HOST = "127.0.0.1"
DB_PORT = 15433
REDIS_PORT = 16380
BACKEND_PORT = 8001
FRONTEND_PORT = 5173

#: 本机固定的 3.12 解释器；其它机器上不存在时自动回落（见 python_candidates）
DSH_PYTHON = Path(
    r"C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime"
    r"\dependencies\python\python.exe"
)

SERVICES: list["Service"] = []


# ══════════════════════════════════════════════════════════════
#  输出
# ══════════════════════════════════════════════════════════════

def say(msg: str = "") -> None:
    print(msg, flush=True)


def ok(msg: str) -> None:
    print(f"  [OK]   {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"  [WARN] {msg}", flush=True)


def info(msg: str) -> None:
    print(f"  [--]   {msg}", flush=True)


def step(n: int, total: int, title: str) -> None:
    print(f"\n[{n}/{total}] {title}", flush=True)


def die(title: str, hints: list[str]) -> None:
    """致命错误：打印原因 + 可操作的处理指引，然后退出。"""
    stop_all()
    say("")
    print(f"  [FAIL] {title}", flush=True)
    if hints:
        print("  → 处理指引：", flush=True)
        for i, h in enumerate(hints, 1):
            print(f"     {i}. {h}", flush=True)
    say("")
    print("════════════════════════════════════════════════════════════", flush=True)
    print(" 启动中止（未启动服务）", flush=True)
    print("════════════════════════════════════════════════════════════", flush=True)
    sys.exit(1)


# ══════════════════════════════════════════════════════════════
#  探测工具
# ══════════════════════════════════════════════════════════════

def tcp_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def port_state(host: str, port: int) -> tuple[str, str]:
    """返回 (状态, 说明)；状态 ∈ serving / free / blocked。

    ★ 两道探测都要做：Windows 预留段 connect 不通但 bind 会 EACCES。
    """
    if tcp_open(host, port):
        return "serving", "已有进程在监听"
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
        return "free", ""
    except OSError as exc:
        code = getattr(exc, "winerror", None) or exc.errno
        if code in (13, 10013):                       # EACCES / WSAEACCES
            return "blocked", f"端口被系统预留或权限拒绝（code={code}）"
        if code in (98, 10048):                       # EADDRINUSE / WSAEADDRINUSE
            return "serving", "端口已被占用（EADDRINUSE）"
        return "blocked", f"{type(exc).__name__}: {exc}"
    finally:
        sock.close()


def http_status(url: str, timeout: float = 3.0) -> int | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return None


def listening_pid(port: int) -> int | None:
    """返回**监听**该端口的 PID；拿不到返回 None。

    ★ 不能用「状态列 == LISTENING」来识别：本环境的 Windows `netstat`
      会把监听行报成 `FIN_WAIT_1`（外部地址通配 + PID 才是可靠特征）。
      实测 `127.0.0.1:5173  0.0.0.0:0  FIN_WAIT_1  21996` —— 这就是 vite 的监听行。
    """
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"],
                capture_output=True, text=True, timeout=10,
                encoding="utf-8", errors="replace",
            ).stdout
            wildcards = {"0.0.0.0:0", "*:*", "[::]:0", "[::]:*"}
            suffix = f":{port}"
            for line in out.splitlines():
                parts = line.split()
                if len(parts) < 5 or not parts[4].isdigit():
                    continue
                local, remote, pid = parts[1], parts[2], int(parts[4])
                if not local.endswith(suffix):
                    continue
                if remote in wildcards or remote.startswith("0.0.0.0:0"):
                    return pid
            return None
        out = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip()
        return int(out.splitlines()[0]) if out else None
    except Exception:
        return None


def proc_name(pid: int) -> str:
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=10,
                encoding="utf-8", errors="replace",
            ).stdout.strip()
            first = out.splitlines()[0] if out else ""
            if first and not first.upper().startswith("INFO"):
                return first.split('","')[0].strip('"') or "?"
            return "?"
        return subprocess.run(
            ["ps", "-p", str(pid), "-o", "comm="],
            capture_output=True, text=True, timeout=10,
        ).stdout.strip() or "?"
    except Exception:
        return "?"


def latest_code_mtime() -> float | None:
    """后端代码（`server/apps` + `server/zhifou`）最后一次改动时间。"""
    newest: float | None = None
    for sub in ("apps", "zhifou"):
        base = SERVER / sub
        if not base.is_dir():
            continue
        for root, _dirs, files in os.walk(base):
            for fn in files:
                if not fn.endswith(".py"):
                    continue
                try:
                    m = os.path.getmtime(os.path.join(root, fn))
                except OSError:
                    continue
                if newest is None or m > newest:
                    newest = m
    return newest


def win_pids_by_cmdline(needle: str) -> list[int]:
    """Windows 兜底：按命令行子串找 python.exe 的 PID。

    ★ 为什么要这一条：本环境的 `netstat -ano` 把监听行报成 `FIN_WAIT_1`，
      `listening_pid()` 取不到 PID。而 `manage.py runserver 127.0.0.1:8001`
      的命令行是稳定可查的 —— `--restart` 靠它才能真的重启。
      非 Windows 返回空列表，调用方自然回落到 `listening_pid`。
    """
    if os.name != "nt":
        return []
    esc = needle.replace("'", "''")
    cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{esc}*' }} | "
        "Select-Object -ExpandProperty ProcessId"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True, text=True, timeout=30,
            encoding="utf-8", errors="replace",
        ).stdout
    except Exception:
        return []
    return [int(x) for x in out.split() if x.strip().isdigit()]


def kill_pid(pid: int) -> bool:
    try:
        if os.name == "nt":
            r = subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"],
                               capture_output=True, timeout=20)
        else:
            r = subprocess.run(["kill", "-9", str(pid)],
                               capture_output=True, timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def _fmt_ts(ts: float | None) -> str:
    if ts is None:
        return "?"
    return time.strftime("%m-%d %H:%M:%S", time.localtime(ts))


def health_json(url: str, timeout: float = 3.0) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:
        return None


def backend_is_stale(health_url: str) -> bool | None:
    """端口上的后端是不是在跑**旧代码**。

    返回 True（旧）/ False（与磁盘一致）/ None（判不出来）。

    ★ 判据是 `/health/` 自报的 `code_stamp`（见 `apps/common/boot.py`）：
      · 缺这个字段 → 旧代码（新代码才有）
      · 比磁盘现值小 → 旧代码（改完没重启）
      · 相等 → 就是当前代码

    ★ 为什么不用「进程启动时间 vs 文件 mtime」：这个环境的 Windows netstat
      把监听行报成 `FIN_WAIT_1`，取不到监听 PID；取不到 PID 就拿不到启动时间。
      而「进程自报加载了哪版代码」不依赖任何 OS 探测，跨平台且可测。
    """
    payload = health_json(health_url)
    if not isinstance(payload, dict):
        return None
    if "code_stamp" not in payload:
        return True                      # 老后端：还没有这个字段
    stamp = payload.get("code_stamp")
    mine = latest_code_mtime()
    if not isinstance(stamp, (int, float)) or mine is None:
        return None
    info(f"后端启动时加载的代码：{_fmt_ts(float(stamp))}"
         f"    磁盘上最后改动：{_fmt_ts(mine)}")
    return float(stamp) < mine - 0.01


def tail(path: Path, lines: int = 30) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return "（日志文件读不到）"
    return "\n".join(text[-lines:]) if text else "（日志为空）"


# ══════════════════════════════════════════════════════════════
#  1. 项目结构
# ══════════════════════════════════════════════════════════════

def check_layout() -> None:
    step(1, 8, "检查项目结构")
    required = {
        SERVER / "manage.py": "Django 入口",
        WEB / "package.json": "前端依赖清单",
        ROOT / "deploy" / "compose.db.yml": "数据库编排",
    }
    missing = [f"{p.relative_to(ROOT)}（{why}）" for p, why in required.items() if not p.exists()]
    if missing:
        die(
            "项目结构不完整，找不到：" + "、".join(missing),
            [
                f"确认脚本放在项目根目录（当前根目录：{ROOT}）",
                "确认代码已完整检出，没有被裁剪或部分复制",
            ],
        )
    for p in required:
        ok(f"{p.relative_to(ROOT)} 存在")


# ══════════════════════════════════════════════════════════════
#  2. Python 解释器
# ══════════════════════════════════════════════════════════════

def _version_of(cmd: list[str]) -> str | None:
    try:
        r = subprocess.run(
            [*cmd, "-c", "import sys;print('%d.%d' % sys.version_info[:2])"],
            capture_output=True, text=True, timeout=20,
        )
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return None


def python_candidates() -> list[tuple[str, list[str]]]:
    """按优先级列出候选解释器；只给"可能是 3.12"的那些。"""
    out: list[tuple[str, list[str]]] = []
    env_py = (os.environ.get("ZF_PYTHON") or "").strip()
    if env_py:
        out.append(("ZF_PYTHON", [env_py]))
    if DSH_PYTHON.exists():
        out.append(("dsh py3.12", [str(DSH_PYTHON)]))
    for name in ("python3.12", "python3", "python", "python3.13", "python3.14"):
        found = shutil.which(name)
        if found:
            out.append((name, [found]))
    py_launcher = shutil.which("py")
    if py_launcher:
        out.append(("py -3.12", [py_launcher, "-3.12"]))
        out.append(("py -3", [py_launcher, "-3"]))

    # 同一个可执行文件可能被多个候选命中，去重但保留首个标签
    seen: set[str] = set()
    unique: list[tuple[str, list[str]]] = []
    for label, cmd in out:
        try:
            key = os.path.normcase(str(Path(cmd[0]).resolve()))
        except Exception:
            key = os.path.normcase(cmd[0])
        if key in seen:
            continue
        seen.add(key)
        unique.append((label, cmd))
    return unique


def _warn_if_env_python_ignored(probed: list[tuple[str, list[str], str]],
                                chosen_label: str, chosen_cmd: list[str],
                                chosen_ver: str) -> None:
    """用户显式指定了 ZF_PYTHON 却没被采用时必须说出来。

    ★ 静默换解释器是这一族里最难查的：他以为在用自己指定的那个，
      实际跑的是另一个；症状（扩展加载失败、登录 500）要到很久以后才现形。
    """
    requested = (os.environ.get("ZF_PYTHON") or "").strip()
    if not requested or chosen_label == "ZF_PYTHON":
        return
    req_ver = next((v for lbl, _, v in probed if lbl == "ZF_PYTHON"), None)
    if len(chosen_cmd) == 1:
        try:
            if Path(chosen_cmd[0]).resolve() == Path(requested).resolve():
                return
        except Exception:
            pass
    warn(
        f"ZF_PYTHON={requested}（Python {req_ver or '不可用'}）未被采用，"
        f"改用 {chosen_label}（Python {chosen_ver}）"
    )


def pick_python(strict_312: bool) -> tuple[str, list[str], str]:
    probed: list[tuple[str, list[str], str]] = []
    for label, cmd in python_candidates():
        ver = _version_of(cmd)
        if ver:
            probed.append((label, cmd, ver))

    if not probed:
        die(
            "没有找到可用的 Python 解释器",
            [
                "安装 Python 3.12：https://www.python.org/downloads/release/python-3129/",
                "或在启动前用环境变量指定：set ZF_PYTHON=D:\\path\\to\\python.exe",
                "Windows 也可安装 py launcher 后重试（脚本会试 py -3.12）",
            ],
        )

    if strict_312:
        for label, cmd, ver in probed:
            if ver == "3.12":
                _warn_if_env_python_ignored(probed, label, cmd, ver)
                ok(f"解释器 {label}  ->  Python {ver}")
                return label, cmd, ver
        found = "、".join(f"{lbl}={ver}" for lbl, _, ver in probed)
        die(
            f"要求 Python 3.12，但只找到：{found}",
            [
                "★ 不要用 3.13/3.14 顶替：.devdeps 里的扩展是 cp312 编译的，"
                "换解释器会让 argon2/PIL/cv2 全部加载失败（表现为登录 500）",
                "安装 3.12：https://www.python.org/downloads/release/python-3129/",
                "或用 ZF_PYTHON 指向 3.12 的解释器路径",
            ],
        )

    # 没有 .devdeps 时才放宽，并明确告知放宽的代价
    for label, cmd, ver in probed:
        parts = tuple(int(x) for x in ver.split("."))
        if parts >= (3, 11):
            _warn_if_env_python_ignored(probed, label, cmd, ver)
            warn(f"未找到 3.12，退用 Python {ver}（{label}）—— 二进制扩展可能不可用")
            return label, cmd, ver
    found = "、".join(f"{lbl}={ver}" for lbl, _, ver in probed)
    die(
        f"Python 版本过低：{found}",
        ["需要 3.11 及以上（推荐 3.12）", "安装后重试，或用 ZF_PYTHON 指定解释器"],
    )
    raise SystemExit(1)   # 让类型检查知道不可达


# ══════════════════════════════════════════════════════════════
#  3. 依赖扩展
# ══════════════════════════════════════════════════════════════

def check_devdeps(py: list[str], env: dict[str, str]) -> None:
    step(3, 8, "检查 Python 依赖扩展（.devdeps）")
    if not DEPS.is_dir():
        die(
            f"缺少依赖目录：{DEPS}",
            [
                "该目录存放本地二进制扩展（argon2/PIL/cv2 等），不属于标准 pip 依赖",
                "从备份或团队共享处恢复 .devdeps 到项目根目录",
                "或改用 pip 安装等价依赖：pip install -r server/requirements.txt",
            ],
        )
    pyds = list(DEPS.rglob("*.pyd")) + list(DEPS.rglob("*.so"))
    ok(f".devdeps 存在（{len(pyds)} 个二进制扩展）")

    probe = subprocess.run(
        [*py, "-c", "import _cffi_backend; print('ok')"],
        capture_output=True, text=True, env=env, timeout=30,
    )
    if probe.returncode != 0 or "ok" not in probe.stdout:
        detail = (probe.stderr or probe.stdout).strip().splitlines()
        die(
            "依赖扩展加载失败：import _cffi_backend 不可用",
            [
                "★ 九成是解释器版本不对：.devdeps 是 cp312，必须配 Python 3.12",
                f"本次使用的解释器：{py[0]}",
                "argon2 缺后端时不会在启动报错，只会在登录时 500",
                f"原始输出：{detail[-1] if detail else '（无）'}",
            ],
        )
    ok("_cffi_backend 可加载（argon2 可用，登录不会 500）")


# ══════════════════════════════════════════════════════════════
#  4. 数据库 / Redis
# ══════════════════════════════════════════════════════════════

def _compose_up() -> bool:
    docker = shutil.which("docker")
    if not docker:
        return False
    try:
        r = subprocess.run(
            [docker, "compose", "-f", str(COMPOSE_FILE), "up", "-d"],
            capture_output=True, text=True, timeout=180,
        )
        if r.returncode != 0:
            info(f"compose 启动失败：{(r.stderr or r.stdout).strip().splitlines()[-1:]}")
            return False
        return True
    except Exception as exc:
        info(f"compose 启动异常：{type(exc).__name__}: {exc}")
        return False


def check_databases(auto_start: bool) -> None:
    step(4, 8, "检查 PostgreSQL / Redis")

    pg_ok = tcp_open(DB_HOST, DB_PORT)
    redis_ok = tcp_open(DB_HOST, REDIS_PORT)

    if pg_ok and redis_ok:
        ok(f"PostgreSQL 可达：{DB_HOST}:{DB_PORT}")
        ok(f"Redis 可达：{DB_HOST}:{REDIS_PORT}")
        return

    if not (pg_ok and redis_ok) and auto_start:
        info("有依赖未就绪，尝试 docker compose up -d ...")
        if _compose_up():
            for _ in range(60):                      # 容器健康检查最长约 30s
                if tcp_open(DB_HOST, DB_PORT) and tcp_open(DB_HOST, REDIS_PORT):
                    break
                time.sleep(1)
            pg_ok = tcp_open(DB_HOST, DB_PORT)
            redis_ok = tcp_open(DB_HOST, REDIS_PORT)

    if pg_ok and redis_ok:
        ok(f"PostgreSQL 已起：{DB_HOST}:{DB_PORT}")
        ok(f"Redis 已起：{DB_HOST}:{REDIS_PORT}")
        return

    bad = []
    if not pg_ok:
        bad.append(f"PostgreSQL {DB_HOST}:{DB_PORT}")
    if not redis_ok:
        bad.append(f"Redis {DB_HOST}:{REDIS_PORT}")
    die(
        "依赖服务未就绪：" + "、".join(bad),
        [
            "手动启动：docker compose -f deploy/compose.db.yml up -d",
            "查看状态：docker compose -f deploy/compose.db.yml ps",
            "★ 端口固定 15433 / 16380；5432 属于另一个项目，连错端口会报"
            "「password authentication failed」，先核端口不要改密码",
            "★ 不要执行 down -v，也不要起名为 tiku_postgres 的旧容器（会写坏数据目录）",
        ],
    )


# ══════════════════════════════════════════════════════════════
#  5. 服务端口
# ══════════════════════════════════════════════════════════════

def ensure_port_free(port: int, label: str, health_url: str) -> bool:
    """端口可用返回 True；已被本项目服务占用返回 False（调用方跳过启动）。"""
    state, detail = port_state("127.0.0.1", port)
    if state == "free":
        ok(f"{label} 端口 {port} 可用")
        return True

    if state == "serving":
        code = http_status(health_url)
        if code is not None and code < 500:
            # ★★ 「已有服务在响应，跳过启动」本身没错，但它会遮住一个更贵的事实：
            #   本项目的 runserver 带 `--noreload`，**改完代码不会自己重启**。
            #   于是双击 start.bat 可能只是一次**静默的空操作** —— 屏幕上只有一行
            #   [WARN]，跑的却是几小时前的旧代码。「我已经重启过了」这句话因此
            #   可以骗过好几个来回（座位表换座的 409 就这样被「重启」了两次）。
            #   所以这里必须把「跑的是哪版代码」判出来，而不是只说「已有服务」。
            pid = listening_pid(port)
            if pid is None and port == BACKEND_PORT:
                # netstat 取不到时按命令行兜底（本环境已知 netstat 状态列不可靠）
                found = win_pids_by_cmdline(f":{port}")
                pid = found[0] if found else None
            owner = f"{proc_name(pid)}，PID {pid}" if pid else "取不到 PID"
            stale = backend_is_stale(health_url) if port == BACKEND_PORT else None
            label_state = {
                True: "跑的是旧代码",
                False: "加载的就是当前代码",
                None: "无法判断新旧",
            }[stale]

            if args.restart and not args.check_only:
                if not pid:
                    die(
                        f"{label}端口 {port} 被占用，但取不到它的 PID，--restart 无法自动重启",
                        [
                            f"关掉当前的启动窗口（Ctrl+C），确认 {port} 空出来后再运行 start.bat",
                            f"或手工查占用：netstat -ano | findstr :{port}",
                            "本环境 netstat 可能把监听行报成 FIN_WAIT_1，属已知现象",
                        ],
                    )
                info(f"{label}端口 {port} 被 {owner} 占用，按 --restart 结束它")
                if not kill_pid(pid):
                    die(
                        f"结束 {owner} 失败（可能权限不足）",
                        [
                            f"以管理员身份重开终端，或手工执行：taskkill /F /PID {pid}",
                            f"再查占用：netstat -ano | findstr :{port}",
                        ],
                    )
                for _ in range(20):
                    time.sleep(0.25)
                    if port_state("127.0.0.1", port)[0] == "free":
                        ok(f"已结束 {owner}，端口 {port} 空出来了")
                        return True
                die(
                    f"已结束 {owner}，但端口 {port} 仍被占用",
                    [f"再查一次占用者：netstat -ano | findstr :{port}"],
                )

            if stale is True:
                # ★ 这里必须中止，不能只 warn：跳过启动 + 旧代码 = 用户以为重启了
                #   但一条改动都没生效。上一次这个情形被忽略，代价是又排查了一轮。
                hints = [
                    "关掉当前启动窗口（Ctrl+C），确认端口空出来后再运行 start.bat",
                    (f"或者直接：start.bat --restart   或   taskkill /F /PID {pid}"
                     if pid else "或者直接：start.bat --restart"),
                    "根因：后端 runserver 带 --noreload，改完代码不会自动重载",
                ]
                if args.check_only:
                    warn(f"{label}端口 {port} 上的服务（{owner}）{label_state}")
                    for h in hints:
                        info(h)
                    return False
                die(f"{label}端口 {port} 上的服务（{owner}）{label_state}，这次启动不会生效", hints)

            if port != BACKEND_PORT:
                # ★ 前端只是 vite dev server：改代码走 HMR 热更新，**不存在「跑旧代码」**。
                #   这里再说「无法判断新旧」会把注意力引到错的方向 —— 上一轮的真因是
                #   后端假重启（--noreload），前端却被跟着怀疑了一遍。
                warn(f"{label}端口 {port} 已有服务在响应（HTTP {code}），跳过启动")
                info(f"占用者：{owner}")
                info("前端是 vite dev server，改完代码自动热更新，不重启也会生效")
                return False

            warn(f"{label}端口 {port} 已有服务在响应（HTTP {code}），跳过启动")
            info(f"占用者：{owner}（{label_state}）")
            return False
        die(
            f"{label} 端口 {port} 被占用，但响应的不是本项目（HTTP {code}）",
            [
                f"查占用进程：netstat -ano | findstr :{port}",
                "Windows 结束进程：taskkill /F /PID <PID>",
                f"或改用其它端口后手动启动{label}",
            ],
        )

    die(
        f"{label} 端口 {port} 不可用：{detail}",
        [
            "这是系统预留/权限问题，不是服务没起",
            "查预留段：netsh int ipv4 show excludedportrange protocol=tcp",
            "换个端口或重启后再试；也可用管理员身份运行一次",
        ],
    )
    return False


# ══════════════════════════════════════════════════════════════
#  6. 前端工具链
# ══════════════════════════════════════════════════════════════

def _which_any(*names: str) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def check_frontend() -> None:
    step(6, 8, "检查前端工具链")
    node = _which_any("node")
    pnpm = _which_any("pnpm")
    if not node:
        die(
            "找不到 node",
            ["安装 Node.js 20 LTS：https://nodejs.org/", "装完重开终端让 PATH 生效"],
        )
    ok(f"node {_node_version(node)}")
    if not pnpm:
        die(
            "找不到 pnpm",
            [
                "安装：npm install -g pnpm",
                "或启用 corepack：corepack enable && corepack prepare pnpm@latest --activate",
            ],
        )
    ok(f"pnpm {_cmd_version([pnpm, '-v'])}")

    if (WEB / "node_modules").is_dir():
        ok("web/node_modules 已就绪")
        return
    info("web/node_modules 缺失，执行 pnpm install（首次较慢）...")
    r = subprocess.run([pnpm, "install"], cwd=str(WEB), timeout=1800)
    if r.returncode != 0:
        die(
            "pnpm install 失败",
            [
                "网络受限时先配镜像：pnpm config set registry https://registry.npmmirror.com",
                "清除残留后重试：删除 web/node_modules 与 web/pnpm-lock.yaml 再 install",
            ],
        )
    ok("依赖安装完成")


def _node_version(node: str) -> str:
    return _cmd_version([node, "-v"]) or "版本未知"


def _cmd_version(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return r.stdout.strip().lstrip("v") if r.returncode == 0 else ""
    except Exception:
        return ""


# ══════════════════════════════════════════════════════════════
#  7. 启动服务
# ══════════════════════════════════════════════════════════════

class Service:
    """一个被托管的子进程：输出同时进控制台与日志文件。"""

    def __init__(self, name: str, cmd: list[str], cwd: Path,
                 env: dict[str, str], log_path: Path) -> None:
        self.name = name
        self.cmd = cmd
        self.cwd = cwd
        self.env = env
        self.log_path = log_path
        self.proc: subprocess.Popen | None = None
        self._out = None

    def start(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        # ★★ 子进程的 stdout 必须落到**文件句柄**，不能接匿名管道。
        #
        #   管道读端属于本进程（以及启动它的终端 / 工具会话）。那边一消失，
        #   子进程下一次写日志就是 EPIPE —— runserver 会直接 exit，
        #   日志里只留一行 `Broken pipe from ('127.0.0.1', N)`。
        #   ★ 症状极具误导性：前端 5173 还开着、页面能打开，但**所有 API 全挂**，
        #     看起来像「后端没起 / 网络问题」，其实是进程已经死了。
        #   实测 2026-11-02 21:15 与 11-03 各中一次。落文件后，本进程退出
        #   （甚至被强杀）都不再影响子进程。
        self._out = open(self.log_path, "wb")
        self._out.write(("# " + " ".join(self.cmd) + "\n\n").encode("utf-8"))
        self._out.flush()
        flags: dict = {}
        if os.name == "nt":
            flags["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            flags["start_new_session"] = True
        self.proc = subprocess.Popen(
            self.cmd, cwd=str(self.cwd), env=self.env,
            stdout=self._out, stderr=subprocess.STDOUT,
            **flags,
        )
        threading.Thread(target=self._tail, daemon=True).start()

    def _tail(self) -> None:
        """读日志文件的新增内容打到控制台。

        本线程随本进程结束，不影响子进程；子进程的输出已经由它自己写进文件。
        """
        pos = 0
        while True:
            try:
                with open(self.log_path, "r", encoding="utf-8", errors="replace") as fh:
                    fh.seek(pos)
                    chunk = fh.read()
                    pos = fh.tell()
            except OSError:
                chunk = ""
            for line in chunk.splitlines():
                # 跳过日志头（`# <命令行>`）与后端 DEBUG 行（启动时几十行 admin 注册）
                if line and not line.startswith("# ") and " DEBUG " not in line:
                    print(f"     [{self.name}] {line}", flush=True)
            if self.proc is not None and self.proc.poll() is not None:
                return
            time.sleep(0.3)

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                        capture_output=True,
                    )
                else:
                    os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
            except Exception:
                pass
        if self._out:
            try:
                self._out.close()
            except Exception:
                pass


def stop_all() -> None:
    for svc in SERVICES:
        svc.stop()


def build_env(py_label: str) -> dict[str, str]:
    """★ 后端环境变量的唯一构造点。

    不做 setdefault 静默兜底：残留的 ZF_DB_ENGINE=sqlite 会让后端连空壳库，
    而现象是「数据全丢了」，不是报错。所以显式清除并打印。
    """
    env = os.environ.copy()

    if env.pop("ZF_DB_ENGINE", None) is not None:
        info("已清除本机环境里的 ZF_DB_ENGINE（避免连到 SQLite 空壳库）")

    fixed = {
        "ZF_DB_HOST": DB_HOST,
        "ZF_DB_PORT": str(DB_PORT),
        "ZF_DB_NAME": "zhifou",
        "ZF_DB_USER": "zhifou",
        "ZF_DB_PASSWORD": (os.environ.get("ZF_DB_PASSWORD") or "zhifou"),
        "ZF_REDIS_URL": f"redis://127.0.0.1:{REDIS_PORT}/0",
        # ★ 显式钉死存储根：LocalStorage 以前按 cwd 推断，服务（cwd=server/）
        #   与从仓库根执行的脚本会各写各的目录，脚本上传的图服务读不到 → 读图 500。
        "ZF_STORAGE_ROOT": str(Path(SERVER) / ".zf-storage"),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
    }
    for key, value in fixed.items():
        old = env.get(key)
        if old and old != value:
            info(f"{key}={old} 被覆盖为 {value}（项目固定配置，见 deploy/README.md）")
        env[key] = value

    # PYTHONPATH 保留调用方已有的条目，但本项目两份必须在最前
    old_path = env.get("PYTHONPATH")
    parts = [str(DEPS), str(SERVER)]
    if old_path:
        parts += [p for p in old_path.split(os.pathsep) if p and p not in parts]
    env["PYTHONPATH"] = os.pathsep.join(parts)

    env.setdefault("ZF_CACHE", "locmem")
    info(f"ZF_CACHE={env['ZF_CACHE']}（要验证 Redis 限流就把该变量设为空后重跑）")
    info(f"解释器 {py_label}")
    return env


def run_migrate(py: list[str], env: dict[str, str], enabled: bool) -> None:
    if not enabled:
        warn("已按 --no-migrate 跳过迁移；若表结构落后，接口可能报错")
        return

    info("检查是否有未应用的迁移 ...")
    chk = subprocess.run(
        [*py, "manage.py", "migrate", "--check"],
        cwd=str(SERVER), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=180,
    )
    if chk.returncode == 0:
        ok("无待应用迁移")
        return

    info("执行 manage.py migrate ...")
    mig = subprocess.run(
        [*py, "manage.py", "migrate"],
        cwd=str(SERVER), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=900,
    )
    out = (mig.stdout or "") + (mig.stderr or "")
    if mig.returncode != 0 or "Traceback" in out:
        die(
            "数据库迁移失败",
            [
                "先确认连的是 15433 而不是 5432（端口错会报 password authentication failed）",
                "看完整输出：cd server && python manage.py migrate",
                "确认库里有 pgvector 扩展（VectorField 迁移依赖它）",
                f"原始输出末行：{out.strip().splitlines()[-1] if out.strip() else '（无）'}",
            ],
        )
    applied = [ln for ln in mig.stdout.splitlines() if ln.startswith("  Applying")]
    ok(f"迁移完成（本次应用 {len(applied)} 条）")


def survives(svc: Service, seconds: float) -> bool:
    """进程在 `seconds` 内没有退出 → True。

    ★ 为什么不能直接 `wait_http`：它一旦发现进程死了就 `die()`，
      连重试的机会都没有。而重启时前端最常见的失败恰恰是
      「刚起就退」（端口/缓存没放开），等两秒再起一次就好了。
    """
    deadline = time.time() + seconds
    while time.time() < deadline:
        if not svc.alive():
            return False
        time.sleep(0.2)
    return True


def wait_port_released(port: int, seconds: float) -> bool:
    """等端口回到 free。返回是否已释放。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if port_state("127.0.0.1", port)[0] == "free":
            return True
        time.sleep(0.25)
    return port_state("127.0.0.1", port)[0] == "free"


def wait_http(svc: Service, url: str, timeout: float, label: str) -> None:
    deadline = time.time() + timeout
    printed = False
    while time.time() < deadline:
        if not svc.alive():
            say("")
            say("  ---- 日志末尾 ----")
            say(tail(svc.log_path, 40))
            say("  ------------------")
            die(
                f"{label} 进程已退出（exit={svc.proc.returncode if svc.proc else '?'}）",
                [
                    f"完整日志：{svc.log_path}",
                    "常见原因：端口被占、迁移未跑、数据库连不上、依赖缺失",
                ],
            )
        code = http_status(url)
        if code == 200:
            ok(f"{label} 就绪：{url}（HTTP {code}）")
            return
        if not printed:
            info(f"等待 {label} 就绪（最长 {int(timeout)}s）...")
            printed = True
        time.sleep(1)

    say("")
    say("  ---- 日志末尾 ----")
    say(tail(svc.log_path, 40))
    say("  ------------------")
    die(
        f"{label} 在 {int(timeout)}s 内未就绪",
        [
            f"完整日志：{svc.log_path}",
            "后端：确认看得到首行 [ENV] DB=postgres:127.0.0.1:15433/zhifou",
            "前端：Vite 首次启动在本机约 20s，若更久看是否在等依赖优化",
        ],
    )


# ══════════════════════════════════════════════════════════════
#  8. 汇总
# ══════════════════════════════════════════════════════════════

def report(backend_up: bool, frontend_up: bool) -> None:
    step(8, 8, "启动完成")
    say("")
    say("════════════════════════════════════════════════════════════")
    if frontend_up:
        say(f"  前端    http://127.0.0.1:{FRONTEND_PORT}/")
    if backend_up:
        say(f"  后端    http://127.0.0.1:{BACKEND_PORT}/health/")
    say(f"  日志    {LOGDIR.relative_to(ROOT)}/dev-backend.log、dev-frontend.log")
    say("  停止    Ctrl+C（两端一起停）")
    say("")
    say("  账号    口令不写在源码里（仓库公开）")
    say("          scripts/.devcreds.local 里有本机开发账号")
    say("          admin 看业务页面；sysadmin 的 org 为空，带 _org_id 的接口会 403")
    say("")
    say("  验收    python scripts/check_env.py --require-postgres")
    say("════════════════════════════════════════════════════════════")


def verify_after_start(py: list[str], env: dict[str, str]) -> None:
    creds = ROOT / "scripts" / ".devcreds.local"
    if not creds.exists():
        warn("缺少 scripts/.devcreds.local，跳过 --verify")
        info("生成：cp scripts/.devcreds.example scripts/.devcreds.local 后填入口令")
        return
    say("")
    info("执行 scripts/check_env.py --require-postgres ...")
    subprocess.run(
        [*py, str(ROOT / "scripts" / "check_env.py"), "--require-postgres"],
        cwd=str(ROOT), env=env,
    )


# ══════════════════════════════════════════════════════════════
#  主流程
# ══════════════════════════════════════════════════════════════

def main() -> int:
    say("════════════════════════════════════════════════════════════")
    say(" 知否 · 本地开发一键启动")
    say(f" 项目根目录 {ROOT}")
    say("════════════════════════════════════════════════════════════")

    check_layout()

    step(2, 8, "选择 Python 解释器")
    py_label, py, py_ver = pick_python(strict_312=DEPS.is_dir())
    env = build_env(py_label)

    check_devdeps(py, env)
    check_databases(auto_start=not args.no_db)

    step(5, 8, "检查服务端口")
    backend_needed = not args.frontend_only
    frontend_needed = not args.backend_only
    backend_free = ensure_port_free(
        BACKEND_PORT, "后端", f"http://127.0.0.1:{BACKEND_PORT}/health/") if backend_needed else False
    frontend_free = ensure_port_free(
        FRONTEND_PORT, "前端", f"http://127.0.0.1:{FRONTEND_PORT}/") if frontend_needed else False

    if frontend_needed:
        check_frontend()

    if args.check_only:
        say("")
        say("  [OK] 环境检查全部通过（--check-only，未启动服务）")
        say("════════════════════════════════════════════════════════════")
        return 0

    step(7, 8, "启动服务")
    atexit.register(stop_all)

    backend_up = False
    if backend_needed and backend_free:
        run_migrate(py, env, args.migrate)
        backend = Service(
            "backend",
            [*py, "manage.py", "runserver", f"127.0.0.1:{BACKEND_PORT}", "--noreload"],
            SERVER, env, LOGDIR / "dev-backend.log",
        )
        info(f"启动后端：runserver 127.0.0.1:{BACKEND_PORT} --noreload")
        backend.start()
        SERVICES.append(backend)
        wait_http(backend, f"http://127.0.0.1:{BACKEND_PORT}/health/", 120, "后端")
        backend_up = True
    elif backend_needed:
        backend_up = True          # 已在运行，算就绪

    frontend_up = False
    if frontend_needed and frontend_free:
        # ★★ 重启时的经典竞态（2026-12-04 实测）：上一轮的 vite 被 --restart 结束后，
        #   新进程可能在**打印任何东西之前**就退出（exit=5），日志里只剩一行命令行。
        #   结果是「后端起来了、前端没起」的半套环境 —— 比两边都没起更难判断：
        #   页面打不开会让人以为后端也挂了，而 start.py 已经中止退出、不再托管任何进程。
        #   （当天实测：手动 pnpm dev 立刻就能起，说明不是依赖问题，只是端口/缓存
        #     还没放开。所以这里对**早期退出**重试一次，先等端口释放再起。）
        frontend = None
        for attempt in (1, 2):
            svc = Service(
                "frontend", [_which_any("pnpm") or "pnpm", "dev"],
                WEB, os.environ.copy(), LOGDIR / "dev-frontend.log",
            )
            info(f"启动前端：pnpm dev（端口 {FRONTEND_PORT}，首次约 20s）")
            svc.start()
            SERVICES.append(svc)
            if survives(svc, 5.0):
                frontend = svc
                break
            code = svc.proc.returncode if svc.proc else "?"
            warn(
                f"前端第 {attempt} 次启动后立即退出（exit={code}），"
                "多为上一轮 vite 尚未完全退出；等待端口释放后重试"
            )
            # 死进程不再由 atexit 托管：留着它会让「已退出」在收尾时再报一次
            if svc in SERVICES:
                SERVICES.remove(svc)
            if not wait_port_released(FRONTEND_PORT, 15):
                break
        if frontend is None:
            die(
                "前端两次启动都立即退出",
                [
                    f"完整日志：{LOGDIR / 'dev-frontend.log'}",
                    f"手工确认端口：netstat -ano | findstr :{FRONTEND_PORT}",
                    "也可以在 web/ 下直接跑 pnpm dev，看它自己报什么错",
                ],
            )
        wait_http(frontend, f"http://127.0.0.1:{FRONTEND_PORT}/", 180, "前端")
        frontend_up = True
    elif frontend_needed:
        frontend_up = True

    report(backend_up, frontend_up)

    if args.verify:
        verify_after_start(py, env)

    if not SERVICES:
        info("没有需要托管的新进程（服务已在运行），本次直接退出")
        return 0

    info("服务运行中，按 Ctrl+C 停止 ...")
    try:
        while True:
            time.sleep(1)
            for svc in SERVICES:
                if not svc.alive():
                    say("")
                    say(f"  [WARN] {svc.name} 已退出（exit={svc.proc.returncode}）")
                    say("  ---- 日志末尾 ----")
                    say(tail(svc.log_path, 30))
                    say("  ------------------")
                    stop_all()
                    return 1
    except KeyboardInterrupt:
        say("")
        info("收到 Ctrl+C，停止服务 ...")
        stop_all()
        ok("已停止")
        return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="start.py",
        description="知否本地开发一键启动：环境检查 → 迁移 → 起后端(8001) → 起前端(5173)",
        epilog="示例：python start.py --check-only   只检查不启动",
    )
    p.add_argument("--check-only", dest="check_only", action="store_true",
                   help="只做环境检查，不启动任何服务")
    p.add_argument("--no-migrate", dest="migrate", action="store_false",
                   help="跳过数据库迁移")
    p.add_argument("--no-db", dest="no_db", action="store_true",
                   help="数据库/Redis 没起时只报错，不自动拉起容器")
    p.add_argument("--backend-only", dest="backend_only", action="store_true",
                   help="只启动后端")
    p.add_argument("--frontend-only", dest="frontend_only", action="store_true",
                   help="只启动前端")
    p.add_argument("--restart", action="store_true",
                   help="端口已被占用时先结束占用进程再启动（解决 --noreload 的「假重启」）")
    p.add_argument("--verify", action="store_true",
                   help="启动成功后执行 scripts/check_env.py --require-postgres")
    parsed = p.parse_args(argv)
    if parsed.backend_only and parsed.frontend_only:
        p.error("--backend-only 与 --frontend-only 不能同时用")
    return parsed


if __name__ == "__main__":
    args = parse_args(sys.argv[1:])
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        stop_all()
        sys.exit(130)
