"""自定义 API Key · 业务读写与解析。

★★ 三级优先级（需求方已确认，不要改顺序）：

    个人 Key（`scope=PERSONAL`, `user=本人`）
      > 机构 Key（`scope=ORG`）
        > 平台环境变量（`ZF_AI_API_KEY`，不落库）

★ 解析结果里带 `source`：调用方要知道「这次用的是谁的 Key」，
  因为**自带 Key 不扣积分**这条判据靠它（见 `apps.ai.orchestrator`）。

★★ 明文只在两处出现：
  1. 写入时（加密后立刻丢弃）
  2. 调用厂商前解密（只在内存里，跟着请求结束消失）
  任何接口都不返回明文——包括管理员接口。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass

from apps.billing.crypto import decrypt_secret, encrypt_secret
from apps.billing.models import (
    ApiCredential,
    CredentialScope,
    CredentialStatus,
)
from apps.common.exceptions import ErrorCode, ValidationFailed, ZfError

logger = logging.getLogger(__name__)


@dataclass
class ResolvedCredential:
    """解析出来的可用来调用的凭据。★ `api_key` 是明文，只在内存。"""

    api_key: str
    #: ★ 已解析为**实际请求地址**：非 custom 供应商恒为目录里的官方地址，
    #:   custom 为用户存的地址。调用方不要再做任何回落（回落即静默降级）。
    base_url: str
    provider: str
    vendor: str
    #: ★ 已解析为**实际模型名**：空（Auto）已回落为该供应商推荐模型。
    #:   编排层直接用它，不要再 `or route.model`。
    model: str
    source: str          # PERSONAL / ORG
    credential_id: int


def fingerprint(api_key: str) -> str:
    """Key 指纹（SHA-256 前 32 位）。用于去重，不可反推明文。"""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:32]


def mask(api_key: str) -> str:
    """掩码：只留末 4 位。★ 短 Key 也不整个露出来。"""
    tail = api_key[-4:] if len(api_key) >= 8 else ""
    return f"****{tail}"


# ══════════════════════════════════════════════════════════════
#  写入
# ══════════════════════════════════════════════════════════════


def _validate_key(api_key: str) -> str:
    key = (api_key or "").strip()
    if len(key) < 8:
        raise ValidationFailed(
            detail="API Key 太短（至少 8 位）。请粘贴完整 Key，不要只填末几位"
        )
    if any(ch.isspace() for ch in key):
        raise ValidationFailed(detail="API Key 不能包含空格或换行")
    return key


def upsert(
    *,
    org_id: int,
    user_id: int | None,
    scope: str,
    vendor: str,
    api_key: str,
    base_url: str = "",
    model: str = "",
) -> ApiCredential:
    """新增或覆盖一把 Key。

    ★ 同一作用域 + 同一**供应商**视为**覆盖**（换了新 Key 不该报「已存在」，
      因为用户本来就是要换掉旧的）。指纹不同才更新密文。
    """
    from apps.ai.providers import catalog

    if scope == CredentialScope.PERSONAL and not user_id:
        raise ValidationFailed(detail="个人 Key 必须指定用户")
    if scope == CredentialScope.ORG and user_id:
        raise ValidationFailed(detail="机构 Key 不能挂在某个用户下")

    # ★ 服务层再拦一次（不能全信 serializer）：vendor 认不出必须报错
    #   并给出可选值，绝不 setdefault 成某个默认供应商
    v = catalog.normalize_vendor(vendor or "")
    if not v:
        allowed = "、".join(s.display_name for s in catalog.VENDORS.values())
        raise ValidationFailed(detail=f"此供应商尚未接入，可选：{allowed}")
    spec = catalog.vendor_spec(v)
    if spec.allow_custom_base_url and not (base_url or "").strip():
        raise ValidationFailed(detail="自建服务必须填写接口地址（Base URL）")
    if not spec.allow_custom_base_url and (base_url or "").strip():
        raise ValidationFailed(
            detail=f"{spec.display_name} 使用官方接口地址，无需填写 Base URL"
        )
    if not (model or "").strip() and not spec.default_model:
        raise ValidationFailed(detail="自建服务必须选择模型名称")

    key = _validate_key(api_key)
    provider = spec.adapter
    model = (model or "").strip()
    fp = fingerprint(key)

    qs = ApiCredential.objects.for_org(org_id).filter(
        scope=scope, vendor=v
    )
    qs = qs.filter(user_id=user_id) if scope == CredentialScope.PERSONAL \
        else qs.filter(user__isnull=True)

    cred = qs.first()
    cipher = encrypt_secret(key)
    last4 = key[-4:] if len(key) >= 8 else ""

    if cred is None:
        return ApiCredential.objects.create(
            org_id=org_id, user_id=user_id, scope=scope, vendor=v,
            provider=provider, model=model[:100],
            base_url=(base_url or "").strip()[:500],
            key_cipher=cipher, key_last4=last4, key_fingerprint=fp,
            status=CredentialStatus.ACTIVE,
        )

    cred.vendor = v
    cred.provider = provider
    cred.model = model[:100]
    cred.key_cipher = cipher
    cred.key_last4 = last4
    cred.key_fingerprint = fp
    cred.base_url = (base_url or "").strip()[:500]
    cred.status = CredentialStatus.ACTIVE
    # 换了 Key，旧的测试结论不再成立
    cred.last_tested_at = None
    cred.last_test_ok = None
    cred.last_test_message = ""
    cred.save(update_fields=[
        "vendor", "provider", "model",
        "key_cipher", "key_last4", "key_fingerprint", "base_url", "status",
        "last_tested_at", "last_test_ok", "last_test_message", "updated_at",
    ])
    return cred


def set_status(*, org_id: int, cred_id: int, status: str) -> ApiCredential:
    cred = ApiCredential.objects.for_org(org_id).filter(pk=cred_id).first()
    if cred is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="Key 不存在")
    cred.status = status
    cred.save(update_fields=["status", "updated_at"])
    return cred


def delete(*, org_id: int, cred_id: int, user_id: int | None, is_admin: bool) -> None:
    """删除。★ 个人只能删自己的；机构 Key 只有管理员能删。"""
    cred = ApiCredential.objects.for_org(org_id).filter(pk=cred_id).first()
    if cred is None:
        raise ZfError(ErrorCode.COMMON_NOT_FOUND, detail="Key 不存在")
    if cred.scope == CredentialScope.ORG and not is_admin:
        raise ZfError(
            ErrorCode.AUTH_FORBIDDEN,
            detail="机构 Key 只有学校平台账户能删除",
        )
    if cred.scope == CredentialScope.PERSONAL and cred.user_id != user_id:
        raise ZfError(ErrorCode.AUTH_FORBIDDEN, detail="只能删除自己的 Key")
    cred.delete()


# ══════════════════════════════════════════════════════════════
#  解析（三级优先级）
# ══════════════════════════════════════════════════════════════


def resolve(
    *, org_id: int, user_id: int | None, provider: str
) -> ResolvedCredential | None:
    """按 个人 → 机构 → （None 表示用平台环境变量）解析。

    ★ 解不开密文时**不抛**，记日志后降级到下一级：
      一把坏掉的个人 Key 不应该让整个机构的 AI 都不能用。
      但必须留下明确的日志——否则「为什么我的 Key 没生效」无从查起。

    ★ 只匹配 ACTIVE 且 vendor 非空的行：vendor="" 是存量未回填的失效行，
      它们已被迁移显式标为 DISABLED，这里再拦一道，双保险。
    """
    from apps.ai.providers import catalog

    candidates = []
    if user_id:
        candidates.append(
            ApiCredential.objects.for_org(org_id).filter(
                scope=CredentialScope.PERSONAL, user_id=user_id,
                provider=provider, status=CredentialStatus.ACTIVE,
            ).exclude(vendor="").first()
        )
    candidates.append(
        ApiCredential.objects.for_org(org_id).filter(
            scope=CredentialScope.ORG, user__isnull=True,
            provider=provider, status=CredentialStatus.ACTIVE,
        ).exclude(vendor="").first()
    )

    for cred in candidates:
        if cred is None:
            continue
        try:
            key = decrypt_secret(cred.key_cipher)
        except Exception:      # noqa: BLE001
            logger.exception(
                "自定义 Key 解密失败 id=%s scope=%s —— 降级到下一级",
                cred.id, cred.scope,
            )
            continue
        try:
            base_url = catalog.base_url_for(cred.vendor, cred.base_url)
            model = catalog.model_for(cred.vendor, cred.model)
        except ValueError as exc:
            # 目录对不上（例如 custom 没存模型）——这行配置是坏的，
            # 记清楚再降级，绝不能拿环境变量里的地址悄悄顶上
            logger.error(
                "自定义 Key 配置不完整，降级到下一级 id=%s vendor=%r：%s",
                cred.id, cred.vendor, exc,
            )
            continue
        return ResolvedCredential(
            api_key=key,
            base_url=base_url,
            provider=cred.provider,
            vendor=cred.vendor,
            model=model,
            source=cred.scope,
            credential_id=cred.id,
        )
    return None


def resolve_by_id(
    *, org_id: int, user_id: int | None, credential_id: int,
) -> ResolvedCredential:
    """按凭证 id 显式解析可用凭据（供多 AI 交叉复核精确路由）。"""
    from apps.ai.providers import catalog

    cred = (
        ApiCredential.objects.for_org(org_id)
        .filter(pk=credential_id, status=CredentialStatus.ACTIVE)
        .exclude(vendor="")
        .first()
    )
    if cred is None:
        raise ValidationFailed(detail=f"指定 AI 凭证 #{credential_id} 不存在或已停用")
    if cred.scope == CredentialScope.PERSONAL and cred.user_id != user_id:
        raise ValidationFailed(detail="无权使用其他教师的个人 AI 凭证")
    try:
        key = decrypt_secret(cred.key_cipher)
        base_url = catalog.base_url_for(cred.vendor, cred.base_url)
        model = catalog.model_for(cred.vendor, cred.model)
    except Exception as exc:  # noqa: BLE001
        raise ValidationFailed(detail=f"凭证 #{credential_id} 配置或密钥无效：{exc}") from exc
    return ResolvedCredential(
        api_key=key,
        base_url=base_url,
        provider=cred.provider,
        vendor=cred.vendor,
        model=model,
        source=cred.scope,
        credential_id=cred.id,
    )


def list_usable(*, org_id: int, user_id: int | None) -> list[dict]:
    """列出当前教师可用（机构级 + 本人个人级）的 ACTIVE 凭证元数据（不含密钥）。"""
    from django.db.models import Q

    qs = (
        ApiCredential.objects.for_org(org_id)
        .filter(status=CredentialStatus.ACTIVE)
        .exclude(vendor="")
    )
    if user_id:
        qs = qs.filter(Q(scope=CredentialScope.ORG) | Q(scope=CredentialScope.PERSONAL, user_id=user_id))
    else:
        qs = qs.filter(scope=CredentialScope.ORG)
    rows: list[dict] = []
    for c in qs.order_by("scope", "id"):
        rows.append({
            "id": c.id,
            "scope": c.scope,
            "vendor": c.vendor,
            "provider": c.provider,
            "model": c.model or "",
            "label": f"{c.vendor} / {c.model or '默认模型'}（{'个人' if c.scope == CredentialScope.PERSONAL else '机构'}）",
        })
    return rows


# ══════════════════════════════════════════════════════════════
#  连通测试
# ══════════════════════════════════════════════════════════════


def test_credential(cred: ApiCredential, *, timeout: int = 20) -> dict:
    """真发一次最小请求验证 Key 能用。

    ★ 判定实现（构造 provider → 发探针 → 异常分档）在
      `apps.billing.probe._probe` —— 与前置 probe **共用一份**，
      这里只负责「已落库」这半边：解密、把结论写回 `last_test_*`。

    ★ 不走 `AIOrchestrator`：编排器会扣积分、会写 `ai_call_log`，
      而「测 Key 能不能用」不该产生计费记录，也不该因为余额不足失败。
    """
    from apps.billing.probe import probe_stored

    result = probe_stored(cred, timeout=timeout)
    return {
        "ok": result.ok,
        "reason": result.reason,
        "message": result.message,
        "model": result.model,
        "tested_at": cred.last_tested_at.isoformat(),
    }
