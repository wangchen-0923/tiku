#!/usr/bin/env sh
# ============================================================================
#  知否 · 本地开发一键启动（macOS / Linux / Git Bash 入口）
#
#  用法：
#      ./start.sh               正常启动
#      ./start.sh --check-only  只检查环境，不启动
#      sh start.sh --help       查看全部选项
#
#  说明：本文件只负责找到解释器并转交 start.py，真正的逻辑只有一份
#       （start.py），不要在这里另写检查逻辑。
# ============================================================================
set -u

cd "$(dirname "$0")" || exit 1

PY="${ZF_PYTHON:-}"
if [ -z "$PY" ]; then
    for candidate in python3.12 python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then
            PY="$candidate"
            break
        fi
    done
fi

if [ -z "$PY" ]; then
    echo "[FAIL] 找不到 Python 解释器" >&2
    echo "       1. 安装 Python 3.12：https://www.python.org/downloads/" >&2
    echo "       2. 或用 ZF_PYTHON 指定解释器路径" >&2
    exit 3
fi

exec "$PY" ./start.py "$@"
