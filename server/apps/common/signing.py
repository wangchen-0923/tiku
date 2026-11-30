"""轻量签名令牌（2026-11-21）。

★★ 为什么用签名而不是在库里建一张「采集会话表」：

  这个令牌的职责只有四件事：往**一个指定批次**传图、查**自己那张卡**的
  识别状态、读**只含姓名学号**的名册。它**不能**读分数明细、不能改分、
  不能调 AI。

  为这点权限加一张表 + 一套过期清理，成本远大于收益。签名式的好处：
    · 零迁移；
    · 天然带时间戳，`max_age` 到期自动失效（不需要定时任务删行）；
    · 内容不可篡改（Django 的 `TimestampSigner` 带 HMAC）。

  代价是**不能提前撤销**——只能等它过期。对一个两小时的采集会话可以接受。

★★ 为什么单独一个模块而不是塞进 `common/views.py`：
  `omr` 与将来的其它「扫码采集」入口都要用；放业务模块里会变成
  「谁先写谁定义」，第二个调用方 import 一个名字很奇怪的地方。

★ `SECRET_KEY` 轮换会让已发出的令牌全部失效。这是**期望行为**：
  轮换密钥通常意味着怀疑泄漏，此时让旧令牌立刻作废才对。
"""

from __future__ import annotations

from typing import Any

from django.core import signing

#: 盐：不同用途的令牌互不通用（拿采集令牌去解别的用途会 BadSignature）
SALT = "zf.collect.v1"

#: 默认有效期：2 小时。一节实训课 + 补拍足够，再长就是白白扩大暴露面。
DEFAULT_MAX_AGE = 2 * 60 * 60


class TokenError(Exception):
    """令牌无效（签名不对 / 过期 / 结构损坏）。"""


def dumps(payload: dict[str, Any]) -> str:
    """签发令牌。`payload` 必须能 JSON 序列化。"""
    return signing.dumps(payload, salt=SALT, compress=True)


def loads(token: str, *, max_age: int = DEFAULT_MAX_AGE) -> dict[str, Any]:
    """验签 + 查过期。失败一律抛 `TokenError`（**不区分**原因）。

    ★ 不把「过期」和「签名错」分开告诉调用方：对攻击者来说，这两种
      反馈同样有用（能用来试探密钥或时间窗）。对老师来说，
      两种情况的处置也一样——重新扫一次二维码。
    """
    try:
        data = signing.loads(token, salt=SALT, max_age=max_age)
    except signing.BadSignature as exc:
        raise TokenError("令牌无效或已过期") from exc
    except Exception as exc:      # noqa: BLE001 —— 结构损坏也按无效处理
        raise TokenError("令牌无效或已过期") from exc
    if not isinstance(data, dict):
        raise TokenError("令牌格式不正确")
    return data
