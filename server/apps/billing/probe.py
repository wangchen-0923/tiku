"""连通测试的**唯一**判定实现（U24 · 先测后存）。

★★ 前置 probe（`POST /billing/keys/probe/`）与已存 Key 的
  `POST /billing/keys/{id}/test/` **共用**这里的 `_probe()` 与
  `classify()`——两条路径的**唯一**差异是「写不写 last_test_*」。
  在两处各写一套判定，必然出现「对话框说连接正常、列表里说失败」
  这种不可调和的口径分裂。

★ probe **不落库、不写 `ai_call_log`、不扣积分**：
  本模块不 import 编排器（`apps.ai.orchestrator`）与计费服务
  （`apps.billing.services`）——从依赖上保证不可能产生计费记录。

★★ 明文 Key 的纪律：

    · 只在函数参数与内存中出现
    · 日志只打 vendor + 指纹 + reason（绝不打 Key）
    · 错误详情出网前经过适配器 `_redact()`（替换 Key 子串）与
      这里的二次替换双保险
    · 响应体里永远只有分档文案 + detail，没有 Key

错误分档（老师看到的是 `message`，`detail` 只进日志与「详情」折叠）：

    VENDOR_UNSUPPORTED  此供应商尚未接入，请联系管理员
    INVALID_KEY         API Key 无效或已过期
    QUOTA_EXCEEDED      该 Key 额度不足
    RATE_LIMITED        厂商限流，稍后再试
    NETWORK             连接不通，检查网络或 Base URL
    MODEL_NOT_FOUND     该模型不可用，换一个模型名
    BASE_URL_BLOCKED    接口地址不允许
    UNKNOWN             测试失败，请稍后重试
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError

logger = logging.getLogger(__name__)

#: probe 出网超时上限（秒）。★ 与 `test_credential` 旧口径一致
MAX_TIMEOUT = 20

#: 同一用户每分钟最多探测次数（SSRF 面 → 端口探测器防护）
_PROBE_LIMIT, _PROBE_WINDOW = 10, 60


# ══════════════════════════════════════════════════════════════
#  分档表（★ 全项目唯一一张）
# ══════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class ProbeReason:
    code: str
    message: str


REASON = {
    "OK": ProbeReason("OK", "连接正常"),
    "VENDOR_UNSUPPORTED": ProbeReason(
        "VENDOR_UNSUPPORTED", "此供应商尚未接入，请联系管理员"),
    "INVALID_KEY": ProbeReason("INVALID_KEY", "API Key 无效或已过期"),
    "QUOTA_EXCEEDED": ProbeReason("QUOTA_EXCEEDED", "该 Key 额度不足"),
    "RATE_LIMITED": ProbeReason("RATE_LIMITED", "厂商限流，请稍后再试"),
    "NETWORK": ProbeReason("NETWORK", "连接不通，检查网络或 Base URL"),
    "MODEL_NOT_FOUND": ProbeReason("MODEL_NOT_FOUND", "该模型不可用，换一个模型名"),
    "BASE_URL_BLOCKED": ProbeReason("BASE_URL_BLOCKED", "接口地址不被允许"),
    "UNKNOWN": ProbeReason("UNKNOWN", "测试失败，请稍后重试"),
}


@dataclass
class ProbeResult:
    ok: bool
    reason: str
    message: str
    model: str = ""
    latency_ms: int = 0
    #: 内部诊断（异常原文 / 已注册适配器列表），只进日志与「详情」
    detail: str = ""
    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "message": self.message,
            "model": self.model,
            "latency_ms": self.latency_ms,
            "detail": self.detail[:400],
        }


# ══════════════════════════════════════════════════════════════
#  异常 → 分档（唯一入口）
# ══════════════════════════════════════════════════════════════


def classify(exc: BaseException, *, api_key: str = "") -> ProbeResult:
    """把异常映射成 (reason, message, detail)。

    ★ 主文案永远是固定的一句人话；异常原文只进 detail。
      界面上不允许出现「厂商拒绝」「未注册的 provider」这类句子。
    """
    from apps.ai.providers import (
        ProviderAuthError,
        ProviderBadResponse,
        ProviderError,
        ProviderQuotaExceeded,
        ProviderRateLimited,
        ProviderTimeout,
    )

    text = _safe_detail(exc, api_key)
    low = low_of(text)

    if "ssrf" in low:
        # 重定向被闸门拦下（经适配器映射成 ProviderBadResponse/30x，
        # 但它是地址问题，不是模型问题）
        r = REASON["BASE_URL_BLOCKED"]
    elif isinstance(exc, ProviderAuthError):
        r = REASON["INVALID_KEY"]
    elif isinstance(exc, ProviderQuotaExceeded):
        r = REASON["QUOTA_EXCEEDED"]
    elif isinstance(exc, ProviderRateLimited):
        r = REASON["RATE_LIMITED"]
    elif isinstance(exc, ProviderTimeout):
        r = REASON["NETWORK"]
    elif isinstance(exc, ProviderBadResponse):
        # 404（模型名/路径不存在）与坏 JSON 同类异常，按内容分档
        if "404" in low or "不存在" in text or "not found" in low:
            r = REASON["MODEL_NOT_FOUND"]
        else:
            r = REASON["UNKNOWN"]
    elif isinstance(exc, ProviderError):
        # ProviderUnavailable 等网络类
        r = REASON["NETWORK"]
    else:
        r = REASON["UNKNOWN"]

    return ProbeResult(
        ok=False, reason=r.code, message=r.message, detail=text,
    )


def low_of(s: str) -> str:
    return (s or "").lower()


def _safe_detail(exc: BaseException, api_key: str) -> str:
    """异常原文：先经适配器 `_redact`，这里再做一次 Key 替换双保险。"""
    text = f"{type(exc).__name__}: {exc}"
    if api_key and len(api_key) >= 8:
        text = text.replace(api_key, "<redacted>")
    return text[:400]


# ══════════════════════════════════════════════════════════════
#  探针本体
# ══════════════════════════════════════════════════════════════


def _probe_payload():
    """探针用的最小脱敏 payload（与旧 `test_credential` 同一做法）。"""
    from apps.ai.masking import sanitize

    payload, _, _ = sanitize({"probe": "ping"}, persist_mapping=False)
    return payload


def _probe(
    *,
    adapter: str,
    api_key: str,
    base_url: str,
    model: str,
    vendor: str,
    timeout: int = MAX_TIMEOUT,
) -> ProbeResult:
    """真发一次最小请求。**唯一的连通判定实现**。

    ★ 不写库、不写 `ai_call_log`、不扣积分（本模块就没有那些依赖）。
    ★ 出网走 SSRF 闸门版 transport（`apps.billing.ssrf.guarded_transport`）。
    """
    from apps.ai.providers import get_provider, registered
    from apps.billing.ssrf import guarded_transport

    t0 = time.monotonic()
    timeout = min(max(timeout, 1), MAX_TIMEOUT)

    try:
        if adapter not in registered():
            return ProbeResult(
                ok=False, reason=REASON["VENDOR_UNSUPPORTED"].code,
                message=REASON["VENDOR_UNSUPPORTED"].message, model=model,
                detail=f"适配器 {adapter!r} 未注册，已注册：{sorted(registered())}",
            )
        provider = get_provider(adapter)
        if hasattr(provider, "with_credentials"):
            provider = provider.with_credentials(
                api_key=api_key, base_url=base_url,
                model=model, transport=guarded_transport,
            )
        resp = provider.invoke(
            payload=_probe_payload(),
            model=model,
            system_prompt="你是连通性探针。只输出 JSON：{\"ok\":true}",
            user_prompt="ping",
            output_schema={
                "type": "object",
                "required": ["ok"],
                "properties": {"ok": {"type": "boolean"}},
            },
            timeout=timeout,
        )
        latency = int((time.monotonic() - t0) * 1000)
        ok = resp is not None
        used_model = resp.model or model
        if ok:
            return ProbeResult(
                ok=True, reason=REASON["OK"].code,
                message=f"连接正常 · {used_model}",
                model=used_model, latency_ms=latency,
            )
        return ProbeResult(
            ok=False, reason=REASON["UNKNOWN"].code,
            message=REASON["UNKNOWN"].message, model=used_model,
            latency_ms=latency, detail="厂商返回为空",
        )
    except ZfError:
        raise                       # 闸门拒绝（SSRF 等）按原语义 400 出去
    except Exception as exc:      # noqa: BLE001
        result = classify(exc, api_key=api_key)
        result.model = model
        result.latency_ms = int((time.monotonic() - t0) * 1000)
        # ★ 日志只有指纹与分档：明文 Key 不进日志
        logger.info(
            "API Key 连通测试 vendor=%s reason=%s latency=%sms detail=%.200s",
            vendor, result.reason, result.latency_ms, result.detail,
        )
        return result


# ══════════════════════════════════════════════════════════════
#  对外入口
# ══════════════════════════════════════════════════════════════


def _resolve_inputs(
    *, vendor: str, base_url: str, model: str,
) -> tuple[str, str, str, str]:
    """vendor / base_url / model → (vendor, base_url, model, adapter)。

    认不出、规则不符都在这里抛 ZfError / ValidationFailed —— 抛错
    必须说清「收到了什么、可选什么」。
    """
    from apps.ai.providers import catalog

    v = catalog.normalize_vendor(vendor or "")
    if not v:
        allowed = [s.key for s in catalog.VENDORS.values()]
        raise ZfError(
            ErrorCode.BILLING_VENDOR_UNSUPPORTED,
            detail="此供应商尚未接入",
            extra={"allowed": allowed},
        )
    spec = catalog.vendor_spec(v)
    try:
        final_base = catalog.base_url_for(v, base_url)
    except ValueError as exc:
        raise ZfError(
            ErrorCode.BILLING_BASE_URL_NOT_ALLOWED, detail=str(exc)
        ) from exc
    if spec.allow_custom_base_url:
        # ★★ SSRF 闸门必须在**出网前**拦：放进 transport 的话，
        #   ZfError 会被适配器的 `_map_exception` 吞成「网络类失败」，
        #   表现成 200 +「连接不通」——地址被拒却像网络不好。
        from apps.billing.ssrf import assert_public_https

        assert_public_https(final_base)
    try:
        final_model = catalog.model_for(v, model)
    except ValueError as exc:
        raise ValidationFailed(detail=str(exc)) from exc
    return v, final_base, final_model, spec.adapter


def probe_credential(
    *, vendor: str, api_key: str, base_url: str = "", model: str = "",
    timeout: int = MAX_TIMEOUT,
) -> ProbeResult:
    """拿**未落库**的凭据试连（先测后存的前置探测）。

    ★ 不落库、不写 `last_test_*`、不产生任何计费记录。
    """
    from apps.billing.credentials import _validate_key

    key = _validate_key(api_key)
    v, final_base, final_model, adapter = _resolve_inputs(
        vendor=vendor, base_url=base_url, model=model,
    )
    return _probe(
        adapter=adapter, api_key=key, base_url=final_base,
        model=final_model, vendor=v, timeout=timeout,
    )


def probe_stored(cred, *, timeout: int = MAX_TIMEOUT) -> ProbeResult:
    """已落库 Key 的连通测试（`POST /keys/{id}/test/` 用）。

    ★ 与 `probe_credential` 唯一的差别：结果写回 `last_test_*`。
      判定逻辑（构造 provider → 发探针 → 分档）全部复用 `_probe`。
    """
    from django.utils import timezone

    from apps.billing.credentials import decrypt_secret
    from apps.billing.models import CredentialStatus

    # 落库的 vendor/model 是原始形态（model 空 = Auto）：
    # 出网前走与前置 probe **同一条**解析（地址回落 / Auto → 推荐模型）
    try:
        v, final_base, final_model, adapter = _resolve_inputs(
            vendor=cred.vendor, base_url=cred.base_url, model=cred.model,
        )
    except ZfError as exc:
        result = ProbeResult(
            ok=False, reason=REASON["VENDOR_UNSUPPORTED"].code,
            message=str(exc.detail) if getattr(exc, "detail", "") else
            REASON["VENDOR_UNSUPPORTED"].message,
            detail=f"vendor={cred.vendor!r} 无法解析为可用配置",
        )
        cred.last_tested_at = timezone.now()
        cred.last_test_ok = False
        cred.last_test_message = result.message[:300]
        cred.save(update_fields=[
            "last_tested_at", "last_test_ok", "last_test_message",
        ])
        return result

    try:
        key = decrypt_secret(cred.key_cipher)
    except Exception:      # noqa: BLE001
        logger.exception("自定义 Key 解密失败 id=%s", cred.id)
        result = ProbeResult(
            ok=False, reason=REASON["UNKNOWN"].code,
            message="这把 Key 已无法解密，请删除后重新添加",
        )
    else:
        result = _probe(
            adapter=adapter, api_key=key,
            base_url=final_base, model=final_model,
            vendor=v, timeout=timeout,
        )

    cred.last_tested_at = timezone.now()
    cred.last_test_ok = result.ok
    # ★ message 落库前截断：列是 varchar(300)，超长 PG 会 DataError
    #   把整个事务打回（V-83 的老坑）
    cred.last_test_message = result.message[:300]
    if cred.status != CredentialStatus.DISABLED:
        cred.save(update_fields=[
            "last_tested_at", "last_test_ok", "last_test_message", "updated_at",
        ])
    else:
        # 停用状态下测试：只记录结论，不改状态
        cred.save(update_fields=[
            "last_tested_at", "last_test_ok", "last_test_message",
        ])
    return result


# ══════════════════════════════════════════════════════════════
#  限流（SSRF 面 → 不许当端口探测器用）
# ══════════════════════════════════════════════════════════════


def acquire_probe_rate(*, org_id: int, user_id: int) -> None:
    """同一用户探测频率上限。超限抛 429（`COMMON.RATE_LIMITED`）。

    ★ 与 AI 限流（apps.ai.limits）分开：那是任务级三层桶，这里是
      一个独立计数器；用 cache.add/incr 原子计数（与 limits._take 同法）。
    """
    import time as _time

    from django.core.cache import cache

    from apps.common.exceptions import ErrorCode as _EC

    slot = int(_time.time() // _PROBE_WINDOW)
    k = f"zf:billing:probe:{org_id}:{user_id}:{slot}"
    if cache.add(k, 1, timeout=_PROBE_WINDOW + 1):
        return
    try:
        n = cache.incr(k)
    except ValueError:
        cache.set(k, 1, timeout=_PROBE_WINDOW + 1)
        return
    if n > _PROBE_LIMIT:
        raise ZfError(
            _EC.COMMON_RATE_LIMITED,
            detail=f"探测太频繁，每分钟最多 {_PROBE_LIMIT} 次",
        )
