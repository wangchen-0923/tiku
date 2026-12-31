"""厂商目录（U24 改造 · 单一事实源）。

★★ 这份目录是「供应商」下拉的**唯一**数据源：

    · 后端：vendor 规范化、base_url 回落、默认模型、probe / save 校验都读这里
    · 前端：`GET /api/v1/billing/providers/` 把它原样吐出去，
      **前端不许硬编码第二份**（写两份必然漂移：后端加了百炼、
      前端没有，老师就永远选不到）

★ `vendor` 与 `provider`（适配器注册名）是两个概念：

    vendor   = 品牌（deepseek / bailian / zhipu / moonshot / custom）
    provider = 协议适配器（目前全是 openai_compat）

  旧实现把两者混在 `ApiCredential.provider` 一个字段里，老师填
  「DeepSeek」照样落库，而 `get_provider("DeepSeek")` 必然抛
  ProviderUnavailable —— 这就是那条「存了也永不生效、还继续扣机构积分」
  脏数据的根因。

★ 各家 base_url / 模型名以厂商官方文档为准（2026-11 核对）：
    DeepSeek  https://api.deepseek.com（/v1 兼容；官方注明与模型版本无关）
              模型 deepseek-flash / deepseek-v4-pro；
              deepseek-chat、deepseek-reasoner 官方已标注 2026-07-24 弃用
    百炼      https://dashscope.aliyuncs.com/compatible-mode/v1（华北2-北京）
              （国际站是 {WorkspaceId}.{region}.maas.aliyuncs.com，
                与国内不通用，故不放进默认目录）
    智谱      https://open.bigmodel.cn/api/paas/v4（★ /v4 段不能丢）
    Moonshot  https://api.moonshot.cn/v1
  模型名随厂商迭代会变：改这里**一处**即可，前后端自动跟着变。

★ `custom`（自建 / 其他）是唯一 `allow_custom_base_url=True` 的项：
    它没有默认地址、没有默认模型 —— base_url 与 model 都必须用户显式给。
    这也意味着 probe 的 SSRF 闸门必须真实存在（见 apps.billing.ssrf）。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class VendorSpec:
    """一家供应商的接入描述。"""

    key: str
    display_name: str
    #: 适配器注册名（apps.ai.providers 注册表里的 key）
    adapter: str
    default_base_url: str
    #: Auto 的落点：model 为空时用它
    default_model: str
    #: 下拉候选（**不含 Auto** —— Auto 是「空串」语义，由前端置顶）
    models: tuple[str, ...] = ()
    #: 「查看文档 ↗」的跳转地址；custom 为空（没有可看的官方文档）
    doc_url: str = ""
    #: 仅 custom 为 True：允许（且要求）用户自填 base_url
    allow_custom_base_url: bool = False
    #: 历史自由文本可能写过的写法（大小写不敏感）
    aliases: tuple[str, ...] = field(default=())


VENDORS: dict[str, VendorSpec] = {
    "deepseek": VendorSpec(
        key="deepseek",
        display_name="DeepSeek 开放平台",
        adapter="openai_compat",
        # 官方参数表给的是 https://api.deepseek.com（/v1 亦可）；
        # 与 openai_compat.DEFAULT_BASE_URL 保持一致，减少无谓行为差
        default_base_url="https://api.deepseek.com/v1",
        default_model="deepseek-flash",
        models=("deepseek-flash", "deepseek-v4-pro"),
        doc_url="https://platform.deepseek.com/api-docs",
        aliases=("deepseek", "深度求索"),
    ),
    "bailian": VendorSpec(
        key="bailian",
        display_name="阿里云百炼（通义千问）",
        adapter="openai_compat",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen3.8-flash",
        models=("qwen3.8-flash", "qwen-vl-max", "qwen-vl-plus", "qwen-plus", "qwen-max", "qwen-flash", "qwen-long"),
        doc_url="https://help.aliyun.com/zh/model-studio/"
                "compatibility-of-openai-with-dashscope",
        aliases=("bailian", "dashscope", "aliyun", "qwen",
                 "阿里云", "百炼", "通义千问", "通义"),
    ),
    "zhipu": VendorSpec(
        key="zhipu",
        display_name="智谱 GLM 开放平台",
        adapter="openai_compat",
        default_base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model="glm-4.6",
        models=("glm-4.6", "glm-4.5-air", "glm-4-flash"),
        doc_url="https://docs.bigmodel.cn/cn/guide/overview",
        aliases=("zhipu", "bigmodel", "glm", "chatglm", "智谱"),
    ),
    "moonshot": VendorSpec(
        key="moonshot",
        display_name="Moonshot Kimi 开放平台",
        adapter="openai_compat",
        default_base_url="https://api.moonshot.cn/v1",
        default_model="kimi-k2.6",
        models=("kimi-k3", "kimi-k2.6", "kimi-k2.5", "moonshot-v1-128k"),
        doc_url="https://platform.moonshot.cn/docs",
        aliases=("moonshot", "kimi", "月之暗面"),
    ),
    "custom": VendorSpec(
        key="custom",
        display_name="自建 / 其他 OpenAI 兼容服务",
        adapter="openai_compat",
        default_base_url="",      # 必须显式填
        default_model="",         # 必须显式选/填
        models=(),                # 自建网关模型名不可预知，前端允许自填
        allow_custom_base_url=True,
        aliases=("custom", "self", "selfhosted", "other", "proxy",
                 "自建", "自建代理", "其他"),
    ),
}


def _normalize_token(raw: str) -> str:
    """小写 + 去空白/连字符/下划线。★ 只做形态归一，不做猜测。"""
    s = (raw or "").strip().lower()
    for ch in " \t-_·/":
        s = s.replace(ch, "")
    return s


_ALIAS_MAP: dict[str, str] = {}
for _key, _spec in VENDORS.items():
    for _a in (_key, *_spec.aliases):
        _t = _normalize_token(_a)
        # 撞车即目录写错（两个 vendor 抢同一个别名）——启动期就炸，
        # 不允许「悄悄以后写的覆盖先写的」
        if _t in _ALIAS_MAP and _ALIAS_MAP[_t] != _key:
            raise RuntimeError(
                f"catalog 别名冲突：{_t!r} 同时属于 "
                f"{_ALIAS_MAP[_t]!r} 与 {_key!r}"
            )
        _ALIAS_MAP[_t] = _key


def normalize_vendor(raw: str) -> str:
    """历史自由文本 / 用户输入 → 规范 vendor key。

    ★ 全仓库唯一的规范化入口：大小写与别名只在这里处理。
      认不出返回 ""，**调用方必须显式处理**（报错并给出可选列表），
      不许 setdefault 成某个默认值 —— 那是静默降级。
    """
    return _ALIAS_MAP.get(_normalize_token(raw), "")


def vendor_spec(vendor: str) -> VendorSpec:
    """按规范 key 取描述。认不出抛 ValueError（消息里带全部可选值）。"""
    spec = VENDORS.get(vendor or "")
    if spec is None:
        raise ValueError(
            f"未知供应商 {vendor!r}，可选：{sorted(VENDORS)}"
        )
    return spec


def vendor_choices() -> list[tuple[str, str]]:
    """`ChoiceField(choices=...)` 用：(key, display_name)。"""
    return [(v.key, v.display_name) for v in VENDORS.values()]


def catalog_payload() -> list[dict]:
    """给前端的目录。**不含适配器内部注册名**（那是实现细节）。"""
    return [
        {
            "vendor": v.key,
            "display_name": v.display_name,
            "doc_url": v.doc_url,
            "default_model": v.default_model,
            "models": list(v.models),
            "allow_custom_base_url": v.allow_custom_base_url,
        }
        for v in VENDORS.values()
    ]


def adapter_for(vendor: str) -> str:
    return vendor_spec(vendor).adapter


def base_url_for(vendor: str, custom: str = "") -> str:
    """实际请求地址。

    ★ 只有 custom 才允许传自填地址；其他 vendor 传了自填地址
      属于调用方错误 —— 显式抛，而不是悄悄忽略（忽略 = 静默降级）。
    """
    spec = vendor_spec(vendor)
    if not spec.allow_custom_base_url and (custom or "").strip():
        raise ValueError(
            f"{spec.display_name} 不支持自定义 Base URL，"
            f"收到 {custom!r}"
        )
    if spec.allow_custom_base_url:
        return (custom or "").strip()
    return spec.default_base_url


def model_for(vendor: str, model: str = "") -> str:
    """实际请求模型：空（= Auto）回落该供应商推荐模型。

    ★ custom 没有推荐模型：留空直接抛（「请选一个模型」），
      不猜一个名字替用户填上。
    """
    spec = vendor_spec(vendor)
    m = (model or "").strip()
    if m:
        return m
    if not spec.default_model:
        raise ValueError("自建服务必须显式选择模型名称")
    return spec.default_model
