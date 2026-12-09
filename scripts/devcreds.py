# -*- coding: utf-8 -*-
"""本地开发凭据读取器（Python 版，与 `scripts/devcreds.js` 同一口径）。

★★ 为什么需要它：`verify_repo_hygiene.py` 的 H3 会扫「已知口令字面量」，
  而 `prepare_batch8_ui_demo.py` / `prepare_batch9_ui_demo.py` 里直接写了
  `set_password("<开发库口令>")` —— 仓库卫生判据因此长期红着（22/23）。
  这些脚本是造演示数据的，改密是正常动作，但**口令不该出现在源码里**。

优先级（与 devcreds.js 一致）：
    环境变量 `ZF_DEV_ADMIN_PASSWORD` → `scripts/.devcreds.local` → 空串

用法：
    from devcreds import admin_user, admin_pass, sysadmin_pass

★ 读不到就返回空串，**不设默认口令** —— 设默认值等于把口令换个地方写死，
  而且会让"没配置"和"配置了"看起来一样（静默降级的典型形态）。
  调用方必须自己判空并给出可执行的提示。
"""
from __future__ import annotations

import os
from pathlib import Path

_LOCAL = Path(__file__).with_name(".devcreds.local")


def _read_local() -> dict[str, str]:
    if not _LOCAL.exists():
        return {}
    out: dict[str, str] = {}
    for line in _LOCAL.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


_LOCAL_VALUES = _read_local()


def _get(key: str, default: str = "") -> str:
    return os.environ.get(key) or _LOCAL_VALUES.get(key) or default


admin_user: str = _get("ZF_DEV_ADMIN_USERNAME", "admin")
admin_pass: str = _get("ZF_DEV_ADMIN_PASSWORD", os.environ.get("PASS", ""))
sysadmin_user: str = _get("ZF_DEV_SYSADMIN_USERNAME", "sysadmin")
sysadmin_pass: str = _get("ZF_DEV_SYSADMIN_PASSWORD")


def require_admin_pass(where: str = "") -> str:
    """取管理员口令；没配置就**明确失败**并告诉对方怎么配。"""
    if not admin_pass:
        raise SystemExit(
            f"{where or '本脚本'} 需要开发库管理员口令：\n"
            f"  请设置环境变量 ZF_DEV_ADMIN_PASSWORD，\n"
            f"  或写入 {_LOCAL}（该文件已被 .gitignore 忽略）\n"
            f"  示例：echo ZF_DEV_ADMIN_PASSWORD=**** >> {_LOCAL}"
        )
    return admin_pass
