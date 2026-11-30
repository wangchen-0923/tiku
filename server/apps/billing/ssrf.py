"""SSRF 闸门：probe / test 出网前的地址校验。

★★ 为什么必须有：`POST /billing/keys/probe/` 接受用户自填的 base_url，
  等于**让服务器替用户发请求**。不设闸的话，这是一个现成的内网端口
  探测器（`http://10.0.0.5:8080`、`http://169.254.169.254` 云元数据……）。

规则（全部满足才放行）：

    · 只允许 `https`（http 一律拒 —— 明文已经够糟，内网更不该被摸）
    · 主机名解析出的**每一个**地址都要过白名单（不是只看第一个：
      DNS 可以按顺序返回公网 + 私网，只查第一个就中招）
    · 拒绝：回环、私有段、链路本地（含 169.254.0.0/16）、IPv6 本地/
      ULA、未指定地址、保留段、组播、CGNAT 100.64.0.0/10
    · **禁止跟随重定向**（OpenAI 兼容端点不需要跳；跳转是绕过校验的
      标准姿势：先指向公网、302 到内网）

★ 已知残余风险（显式记录，不假装没有）：DNS rebinding —— 校验与建连
  之间地址可能变化。彻底堵死需要把「校验过的 IP」钉进连接层
  （自定义 HTTPSConnection + TLS SNI），本期不做；限流（10 次/分钟/用户）
  把探测效率压到没有价值的程度。

★ transport 签名与 `OpenAICompatProvider._urllib_transport` 一致：
  `(payload, *, url, headers, timeout) -> dict`，可直接注入
  `with_credentials(transport=...)`。
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from apps.common.exceptions import ErrorCode, ZfError

logger = logging.getLogger(__name__)

#: 拒绝的地址段说明（按命中顺序给出人话）
_FORBIDDEN_NETS: tuple[tuple[str, str], ...] = (
    ("100.64.0.0/10", "运营商级 NAT 段"),
    ("fc00::/7", "IPv6 唯一本地地址"),
)

#: 私有段判定用 ipaddress 自带属性，这里只补它没有的


def _addr_forbidden(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str:
    """地址 → 拒绝原因；空串 = 放行。"""
    if ip.is_loopback:
        return "回环地址"
    if ip.is_private:
        return "私有网段"
    if ip.is_link_local:
        return "链路本地地址（含 169.254.0.0/16）"
    if ip.is_unspecified:
        return "未指定地址（0.0.0.0 / ::）"
    if ip.is_reserved:
        return "保留地址"
    if ip.is_multicast:
        return "组播地址"
    for cidr, label in _FORBIDDEN_NETS:
        if ip in ipaddress.ip_network(cidr):
            return label
    return ""


def assert_public_https(url: str) -> None:
    """校验一个 URL；不合法抛 `BILLING.BASE_URL_NOT_ALLOWED`（400）。"""
    parsed = urllib.parse.urlsplit(url or "")
    if parsed.scheme.lower() != "https":
        raise ZfError(
            ErrorCode.BILLING_BASE_URL_NOT_ALLOWED,
            detail="接口地址必须使用 https",
        )
    host = parsed.hostname
    if not host:
        raise ZfError(
            ErrorCode.BILLING_BASE_URL_NOT_ALLOWED,
            detail="接口地址缺少主机名",
        )
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise ZfError(
            ErrorCode.BILLING_BASE_URL_NOT_ALLOWED,
            detail=f"接口地址的主机名无法解析：{host}",
        ) from exc

    seen: set[str] = set()
    for info in infos:
        if info[0] not in (socket.AF_INET, socket.AF_INET6):
            continue
        raw = info[4][0]
        if raw in seen:
            continue
        seen.add(raw)
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            continue
        reason = _addr_forbidden(ip)
        if reason:
            # ★ 拒因要具体到地址：只说「不允许」等于让人瞎猜
            raise ZfError(
                ErrorCode.BILLING_BASE_URL_NOT_ALLOWED,
                detail=f"接口地址被拒绝：{host} 解析到 {raw}（{reason}）",
            )


class _BlockRedirect(urllib.request.HTTPRedirectHandler):
    """把 3xx 当错误抛 —— 重定向是绕过地址校验的标准姿势。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        raise urllib.error.HTTPError(
            newurl, code,
            f"重定向被 SSRF 闸门拦截：{req.full_url} → {newurl}",
            headers, fp,
        )


_OPENER = urllib.request.build_opener(_BlockRedirect)


def guarded_transport(
    payload: dict[str, Any], *, url: str, headers: dict[str, str],
    timeout: int,
) -> dict[str, Any]:
    """带 SSRF 闸门的传输（probe / test 共用）。

    与 `_urllib_transport` 的差异只有两处：出网前 `assert_public_https`、
    重定向被拦。JSON 解析失败同样抛 `ProviderBadResponse`，
    让 probe 的错误分档保持同一条路。
    """
    assert_public_https(url)
    from apps.ai.providers import ProviderBadResponse

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:  # noqa: S310
            body = resp.read()
    except urllib.error.HTTPError:
        raise                       # HTTPError 交给适配器的错误映射
    try:
        return json.loads(body.decode("utf-8", errors="replace"))
    except (json.JSONDecodeError, ValueError):
        raise ProviderBadResponse(
            f"厂商响应不是 JSON（URL {url}）："
            f"{body.decode('utf-8', errors='replace')[:400]!r}"
        ) from None
