"""存量 `ApiCredential` 的 vendor 回填（0003 迁移与独立脚本共用）。

★★ 设计约束：

    · **幂等**：以「vendor 已非空的行不再处理」+「重复者保持空串」保证
      重复执行结果一致；唯一约束排除了 vendor="" 的行，所以失败者
      不会被约束拦住。
    · **不猜**：认不出的 provider（如 "OpenAI"）保持 vendor="" 并显式
      DISABLED + 人话提示，绝不映射成某个「大概是的」供应商。
    · **不删数据**：重复行只标失效，不物理删除（审计口径）。

回填规则（按行）：

    1. provider 能被 catalog 别名认出（deepseek/zhipu/…）：
       地址为空或与该供应商官方地址一致 → 归入该供应商；
       地址指向别家 → 按地址归入那家；地址谁都不是 → 归入 custom。
    2. provider == "openai_compat"（适配器名，老表单的默认值）且地址为空：
       旧行为实际回落 DeepSeek 默认地址 → 归入 deepseek（行为保持不变）。
    3. provider 认不出：地址能对上一家 → 归入那家；否则 → 失效。
    4. custom 但没存模型：无法凭空补模型 → 保持空串 + 失效 + 提示。
    5. 归并后同 (org, scope, user) 出现重复 vendor：保留 id 最小的一条，
       其余保持空串 + 失效 + 提示。
"""

from __future__ import annotations

from collections import defaultdict

from apps.ai.providers import catalog

#: 迁移里落库的列（历史模型与真实模型同名，字段一致）
_WRITE_FIELDS = (
    "vendor", "provider", "base_url", "status",
    "last_test_ok", "last_test_message",
)


def _strip_version_segment(url: str) -> str:
    """去掉结尾的版本段（/v1、/v4……）。

    ★ DeepSeek 官方 `https://api.deepseek.com` 与 `/v1` 是**同一个**端点
      （官方注明 v1 与模型版本无关），按「带不带 /v1」区分会把
      真正的官方地址误判成自建。
    """
    import re

    return re.sub(r"/v\d+$", "", url or "").rstrip("/")


def _match_url(base_url: str) -> str:
    """地址 → 供应商 key。忽略版本段差异与前缀子路径。"""
    b = (base_url or "").strip().rstrip("/").lower()
    if not b:
        return ""
    for key, spec in catalog.VENDORS.items():
        if key == "custom":
            continue
        d = spec.default_base_url.rstrip("/").lower()
        if b == d or b.startswith(d + "/"):
            return key
        if _strip_version_segment(b) == _strip_version_segment(d):
            return key
    return ""


def classify_row(provider: str, base_url: str) -> tuple[str, str, str]:
    """(provider, base_url) → (vendor, 新 base_url, 说明)。

    vendor 为 "" 表示「认不出，应显式失效」。
    """
    raw_provider = (provider or "").strip()
    base = (base_url or "").strip()
    v = catalog.normalize_vendor(raw_provider)

    if v and v != "custom":
        spec = catalog.VENDORS[v]
        if not base or _match_url(base) == v:
            return v, "", ""
        by_url = _match_url(base)
        if by_url:
            return by_url, "", (
                f"原记录写的是 {raw_provider!r} 但地址指向 {_match_url(base)}，"
                f"按地址归入 {by_url}"
            )
        return "custom", base, (
            f"原记录写的是 {raw_provider!r} 但地址无法识别，归入自建"
        )

    if v == "custom":
        return "custom", base, ""

    # provider 认不出：openai_compat + 空地址 = 旧行为回落 DeepSeek
    if raw_provider.lower() == "openai_compat" and not base:
        return "deepseek", "", "原记录只写了适配器名且未填地址，按旧默认地址归入 DeepSeek"

    if base:
        by_url = _match_url(base)
        if by_url:
            return by_url, "", (
                f"原记录 provider={raw_provider!r} 无法识别，按地址归入 {by_url}"
            )
        return "custom", base, (
            f"原记录 provider={raw_provider!r} 无法识别，地址也无法识别，归入自建"
        )

    return "", "", f"原记录 provider={raw_provider!r} 无法识别且未填地址"


#: 本模块写下的失效提示前缀（用于撤销自己上一次的误判：
#: 用户手动停用的行**不在**其中，绝不能被回填擅自重新启用）
_BACKFILL_FAILURE_PREFIXES = (
    "此供应商尚未接入：",
    "同一供应商已保留较早的一把 Key",
    "自建 Key 需要补选模型",
)


def _is_backfill_failure_message(msg: str) -> bool:
    return any((msg or "").startswith(p) for p in _BACKFILL_FAILURE_PREFIXES)


def _group_key(row) -> tuple:
    return (row.org_id, row.scope, row.user_id or 0)


def backfill_queryset(cred_model, *, apply: bool = True) -> dict:
    """对一个 ApiCredential 查询集做回填（真实/历史模型通用）。

    返回 `{stats, rows}`：rows 是逐行决策（dry-run 报告用），
    stats 是四类计数 + untouched。
    """
    rows_out: list[dict] = []
    stats = {
        "matched": 0, "invalid": 0, "duplicates": 0,
        "custom_missing_model": 0, "untouched": 0, "repaired": 0,
    }

    all_rows = list(cred_model.objects.all().order_by("id"))
    # 幂等锚点：vendor 已非空的行先占坑（重跑时上次的赢家天然在场）
    taken: dict[tuple, set] = defaultdict(set)
    for r in all_rows:
        if r.vendor:
            taken[_group_key(r)].add(r.vendor)

    for r in all_rows:
        if r.vendor:
            # ★ vendor 已回填但失效提示还在 —— 只可能是上一轮回填误判
            #   留下的（用户手动停用不会带这些消息）。撤销自己的误判：
            #   清提示、还原 ACTIVE。
            if _is_backfill_failure_message(r.last_test_message or ""):
                stats["repaired"] += 1
                rows_out.append({
                    "id": r.id, "provider": r.provider, "base_url": r.base_url,
                    "vendor": r.vendor, "action": "repaired",
                    "note": "撤销上一轮回填误判：还原为启用",
                })
                if apply:
                    r.status = "ACTIVE"
                    r.last_test_message = ""
                    r.save(update_fields=["status", "last_test_message"])
            else:
                stats["untouched"] += 1
            continue

        vendor, base, note = classify_row(r.provider, r.base_url)
        action = ""
        new_status = r.status
        was_failure = _is_backfill_failure_message(r.last_test_message or "")

        if not vendor:
            action = "invalid"
            new_status = "DISABLED"
            message = f"此供应商尚未接入：{note}"
        elif vendor == "custom" and not (r.model or "").strip():
            # custom 没有推荐模型，也不能替用户猜一个 → 显式失效
            vendor = ""
            action = "custom_missing_model"
            new_status = "DISABLED"
            message = "自建 Key 需要补选模型：请删除后重新添加并选择模型名称"
        elif vendor in taken[_group_key(r)]:
            vendor = ""
            action = "duplicates"
            new_status = "DISABLED"
            message = "同一供应商已保留较早的一把 Key，这条重复的已停用"
        else:
            action = "matched"
            message = note
            # 上一次回填误判（本模块写的失效提示）要能撤销：
            # 那次 DISABLED 是我们写的，不是用户停用的
            if was_failure:
                new_status = "ACTIVE"
            taken[_group_key(r)].add(vendor)

        stats[action] = stats.get(action, 0) + 1
        rows_out.append({
            "id": r.id,
            "provider": r.provider,
            "base_url": r.base_url,
            "vendor": vendor,
            "action": action,
            "note": message or note,
        })

        if not apply:
            continue
        if action == "matched":
            r.vendor = vendor
            r.provider = catalog.adapter_for(vendor)
            r.base_url = base
            # 误判撤销时要清掉自己写的失效提示；正常命中的行不动
            # 原有测试结论（那可能是真测出来的）
            if message or was_failure:
                r.last_test_message = (message or "")[:300]
        else:
            r.vendor = ""          # 失败者保持空串（唯一约束排除项）
            r.last_test_ok = False
            r.last_test_message = message[:300]
        r.status = new_status
        r.save(update_fields=list(_WRITE_FIELDS))

    return {"stats": stats, "rows": rows_out}
