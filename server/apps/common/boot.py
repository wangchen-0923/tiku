"""进程启动快照：后端自报「我加载的是哪一版代码」。

★★ 为什么需要这个模块

  `manage.py runserver --noreload` **改完代码不会自己重载**。而 `start.py`
  看到端口上有服务在响应就「跳过启动」—— 于是「我已经重启过了」这句话可以
  骗过好几个来回：屏幕上只有一行 [WARN]，跑的却是几小时前的旧代码。
  （座位表换座报 409 那个缺陷，就因为这一点被「重启」了两次仍然复现。）

  让进程在启动时把「当时看到的代码时间戳」记下来，`/health/` 原样吐出，
  `start.py` 拿它和磁盘现值一比就能判定新旧 —— 不需要任何 OS 探测。
  实测本环境里 Windows `netstat` 会把监听行报成 `FIN_WAIT_1`（取 PID 不可靠），
  这个判据跨平台、可测，也不依赖 psutil。

★ 为什么取「目录里最新的 .py mtime」而不是 git commit：
  开发机上代码就是改动源，工作区可能是脏的、也可能没提交；mtime 恰好对应
  「这个人刚改了哪一版」，正是要回答的问题。

★ 为什么必须由 `settings` 导入本模块：
  `apps/common/health.py` 是**请求时惰性导入**的，那里的模块级常量只代表
  「第一次探活」的时刻，不代表进程启动时刻。`settings` 保证进程启动即加载一次。
"""

from __future__ import annotations

import os
from pathlib import Path

# `server/apps/common/boot.py` → parents[2] 即 `server/`
_SERVER_DIR = Path(__file__).resolve().parents[2]


def _newest_mtime() -> float:
    newest = 0.0
    for sub in ("apps", "zhifou"):
        base = _SERVER_DIR / sub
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
                if m > newest:
                    newest = m
    return round(newest, 3)


#: 本进程启动时，`server/apps` + `server/zhifou` 里最新的 `.py` 修改时间（epoch 秒）。
#: `/health/` 原样返回；与磁盘现值不等 ⇒ 这个进程跑的是旧代码。
CODE_STAMP: float = _newest_mtime()
