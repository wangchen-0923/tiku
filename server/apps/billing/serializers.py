"""计费 · 序列化层。

★ 设置项写的是 `org.ai_config` 的扁平字段（不是新表）：
  `get_config("ai.credit_yuan_per_point", org=org)` 读的就是这里。
  新增/改名必须同时改 `apps/common/config.py` 的 DEFAULTS。
"""

from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from apps.billing.models import ApiCredential, CreditLedger


#: 设置项 → 校验规则。★ 与 DEFAULTS 里的 `ai.credit_*` 一一对应
SETTING_FIELDS: dict[str, Decimal] = {
    "credit_yuan_per_point": Decimal("0.000001"),
    "credit_monthly_quota_teacher": Decimal("0"),
    "credit_monthly_quota_org_admin": Decimal("0"),
    "credit_low_balance_threshold": Decimal("0"),
}


class CreditSettingsSerializer(serializers.Serializer):
    """积分规则（学校平台管理员可改）。"""

    credit_yuan_per_point = serializers.DecimalField(
        max_digits=12, decimal_places=6, required=False,
        min_value=Decimal("0.000001"), max_value=Decimal("1000"),
        help_text="1 积分折合多少元",
    )
    credit_monthly_quota_teacher = serializers.DecimalField(
        max_digits=14, decimal_places=4, required=False,
        min_value=Decimal("0"), max_value=Decimal("10000000"),
        help_text="教师每月发放积分",
    )
    credit_monthly_quota_org_admin = serializers.DecimalField(
        max_digits=14, decimal_places=4, required=False,
        min_value=Decimal("0"), max_value=Decimal("10000000"),
        help_text="学校平台账户每月发放积分",
    )
    credit_low_balance_threshold = serializers.DecimalField(
        max_digits=14, decimal_places=4, required=False,
        min_value=Decimal("0"),
        help_text="低于此值前端提示额度将尽",
    )

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("至少要修改一项设置")
        return attrs


class CreditLedgerSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True, default=None)

    class Meta:
        model = CreditLedger
        fields = [
            "id", "direction", "scene", "delta", "balance_after",
            "period", "ref_type", "ref_id", "remark", "username", "created_at",
        ]
        read_only_fields = fields


class AdjustSerializer(serializers.Serializer):
    user_id = serializers.IntegerField(required=False, allow_null=True)
    delta = serializers.DecimalField(
        max_digits=14, decimal_places=4,
        help_text="正数为增加，负数为扣减；不能为 0",
    )
    remark = serializers.CharField(
        max_length=200, help_text="★ 必填：调账要能说清是谁为什么加的"
    )

    def validate_delta(self, value):
        if value == 0:
            raise serializers.ValidationError("调账金额不能为 0")
        return value


class GrantRunSerializer(serializers.Serializer):
    period = serializers.RegexField(
        r"^\d{4}-(0[1-9]|1[0-2])$", required=False,
        help_text="账期 YYYY-MM，默认本月",
    )
    user_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False,
        help_text="只发指定用户；不传则发全机构",
    )


class QuotaSetSerializer(serializers.Serializer):
    """给单个教师设月配额（批次 D）。

    ★ `monthly_quota: null` 与 `0` 是两件事，别合并成一个「清空」按钮：
      null = 跟随「积分规则」里的角色默认值（以后改规则他也跟着变）；
      0    = 这个账号不发放（改规则也不变）。
    """

    monthly_quota = serializers.DecimalField(
        max_digits=14, decimal_places=4,
        required=True, allow_null=True,
        help_text="null = 恢复按角色默认；0 = 不发放；正数 = 固定额度",
    )

    def validate_monthly_quota(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("配额不能为负；不想发放请填 0")
        return value


class QuotaBulkSerializer(serializers.Serializer):
    """批量设月配额：`user_ids` 与 `apply_all_teachers` 二选一。"""

    monthly_quota = serializers.DecimalField(
        max_digits=14, decimal_places=4,
        required=True, allow_null=True,
        help_text="null = 恢复按角色默认；0 = 不发放；正数 = 固定额度",
    )
    user_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, allow_empty=False,
        help_text="要改的账号 id 列表",
    )
    apply_all_teachers = serializers.BooleanField(
        required=False, default=False,
        help_text="true = 本机构全部在岗教师（忽略 user_ids）",
    )

    def validate_monthly_quota(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("配额不能为负；不想发放请填 0")
        return value

    def validate(self, attrs):
        if not attrs.get("apply_all_teachers") and not attrs.get("user_ids"):
            raise serializers.ValidationError(
                {"user_ids": "请指定 user_ids，或显式传 apply_all_teachers=true"}
            )
        return attrs


# ══════════════════════════════════════════════════════════════
#  自定义 API Key（U24）
# ══════════════════════════════════════════════════════════════


class ApiCredentialSerializer(serializers.ModelSerializer):
    """返回给前端的 Key 信息。★ 只给末四位，永不回明文。"""

    key_masked = serializers.SerializerMethodField()
    #: 品牌中文名来自 catalog（单一事实源）——前端不许自己再映射一遍
    vendor_display = serializers.SerializerMethodField()

    class Meta:
        model = ApiCredential
        fields = [
            "id", "scope", "vendor", "vendor_display", "provider", "model",
            "base_url", "key_masked", "key_last4",
            "status", "last_tested_at", "last_test_ok", "last_test_message",
            "created_at",
        ]
        read_only_fields = fields

    def get_key_masked(self, obj) -> str:
        return f"****{obj.key_last4}" if obj.key_last4 else "****"

    def get_vendor_display(self, obj) -> str:
        from apps.ai.providers import catalog

        spec = catalog.VENDORS.get(obj.vendor or "")
        # ★ 空串 = 存量未回填，界面要显式提示失效，不能装作一家厂商
        return spec.display_name if spec else "（此供应商尚未接入）"


class ApiCredentialUpsertSerializer(serializers.Serializer):
    """新增 / 覆盖一把 Key。

    ★ `vendor` 是唯一的厂商入口（大小写与别名在 catalog.normalize_vendor
      一处处理）；`provider`（适配器注册名）不再接受用户输入，由 vendor 派生。
    """

    scope = serializers.ChoiceField(
        choices=["PERSONAL", "ORG"], default="PERSONAL",
        help_text="PERSONAL = 只用我自己的；ORG = 全机构共用（需学校平台账户）",
    )
    vendor = serializers.CharField(
        max_length=50, required=True,
        help_text="供应商 key（deepseek / bailian / zhipu / moonshot / custom）",
    )
    api_key = serializers.CharField(
        max_length=500, write_only=True,
        help_text="★ 明文只在这一刻出现，落库前即加密",
    )
    base_url = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default="",
        help_text="仅「自建 / 其他」需要且必须填写；其余供应商传了就拒绝",
    )
    model = serializers.CharField(
        max_length=100, required=False, allow_blank=True, default="",
        help_text="空 = Auto（用该供应商的推荐模型）；自建服务必填",
    )

    def validate_vendor(self, value):
        from apps.ai.providers import catalog

        v = catalog.normalize_vendor(value or "")
        if not v:
            # ★ 报错必须带上可选列表：老师填「DeepSeek」认得出，填别的
            #   要让他知道能填什么，而不是一句「无效」
            allowed = "、".join(s.display_name for s in catalog.VENDORS.values())
            raise serializers.ValidationError(
                f"此供应商尚未接入，可选：{allowed}"
            )
        return v

    def validate(self, attrs):
        from apps.ai.providers import catalog

        spec = catalog.vendor_spec(attrs["vendor"])
        base_url = (attrs.get("base_url") or "").strip()
        model = (attrs.get("model") or "").strip()

        if spec.allow_custom_base_url:
            if not base_url:
                raise serializers.ValidationError(
                    {"base_url": "自建服务必须填写接口地址（Base URL）"}
                )
        elif base_url:
            raise serializers.ValidationError(
                {"base_url": f"{spec.display_name} 使用官方接口地址，无需填写"}
            )
        if not model and not spec.default_model:
            raise serializers.ValidationError(
                {"model": "自建服务必须选择模型名称"}
            )

        attrs["base_url"] = base_url
        attrs["model"] = model
        return attrs


class CredentialStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=["ACTIVE", "DISABLED"])


class ApiCredentialProbeSerializer(serializers.Serializer):
    """前置探测（先测后存）：拿**未落库**的凭据试连。

    ★ 与 `ApiCredentialUpsertSerializer` 字段一致但不含 `scope`——
      probe 不落库，作用域无意义。
    """

    vendor = serializers.CharField(
        max_length=50, required=True,
        help_text="供应商 key；大小写与别名在 catalog 一处归一",
    )
    api_key = serializers.CharField(
        max_length=500, required=True, write_only=True,
        help_text="★ 明文只在内存与请求体里，不进日志、不进错误响应",
    )
    base_url = serializers.CharField(
        max_length=500, required=False, allow_blank=True, default="",
        help_text="仅「自建 / 其他」需要且必须填写",
    )
    model = serializers.CharField(
        max_length=100, required=False, allow_blank=True, default="",
        help_text="空 = Auto（用该供应商的推荐模型）",
    )
