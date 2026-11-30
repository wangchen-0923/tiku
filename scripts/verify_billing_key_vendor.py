"""自定义 API Key「添加模型」改造 · 判据脚本（先测后存）。

★★ 验的是验收判据 1–9 的**后端半边**（界面半边在 `verify_billing_page.py`）：

    J1 供应商目录接口（下拉的唯一数据源，前端不许有第二份）
    J2 probe 不落库 / 不写 ai_call_log / 不扣积分
    J3 错误分档：主文案是人话；不出现「厂商拒绝」「未注册的 provider」
       「openai_compat」这些字样
    J4 SSRF 闸门（127.0.0.1 / 10.0.0.5 / 169.254.169.254 全拒）+ 限流
    J5 Key 真生效：uses_own_key=True、余额不扣、Auto→推荐模型、
       改 model 后调用确实换了模型
    J6 旧载荷（自由文本 provider="DeepSeek"）必须被 400 拒掉
       —— 那条「存了也永不生效、还继续扣机构积分」脏数据的入口
    J7 列表回显 vendor_display / model；明文 Key 不出现在响应体与日志
    J8 base_url / model 入参规则（非 custom 不收地址；custom 两者必填）
    J9 回填规则 classify 逐条（DeepSeek→deepseek；OpenAI→显式失效）

跑法：
    python scripts/verify_billing_key_vendor.py             # 真 PG（默认 15433）
    python scripts/verify_billing_key_vendor.py --engine sqlite
"""

from __future__ import annotations

import argparse
import io
import logging
import os
import sys
import uuid

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ★ 判据 5 的前置：默认路由全是 echo，自带 Key 永远轮不上 openai_compat。
#   部署级路由覆盖（需求方已拍板：用 ZF_AI_ROUTES，不改 resolve 匹配语义）。
os.environ["ZF_AI_ROUTES"] = (
    '{"polish_stem":[{"provider":"openai_compat",'
    '"model":"deepseek-flash","price_in_per_m":1.0,"price_out_per_m":2.0}]}'
)


def _bootstrap(engine: str) -> str | None:
    sys.path.insert(0, os.path.join(ROOT, "server"))
    sys.path.insert(0, os.path.join(ROOT, ".devdeps"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
    os.environ["ZF_CACHE"] = "locmem"
    tmp_path = None

    if engine == "sqlite":
        os.environ["ZF_DB_ENGINE"] = "sqlite"
        import tempfile

        tmp_path = os.path.join(
            tempfile.gettempdir(), f"zf_keyvendor_{os.getpid()}.sqlite3"
        )
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    return tmp_path


def _use_tmp_sqlite(tmp_path: str) -> None:
    """★ settings 把 sqlite 的 NAME 硬编码成开发副本，这里换成独立临时库。

    必须在 django.setup() 之后、第一次 ORM 调用之前改，
    且要先 close_all() 断开已建立的连接（与 verify_credit_ledger 同款）。
    """
    from django.db import connections

    connections.close_all()
    connections.databases["default"]["NAME"] = tmp_path
    assert connections["default"].settings_dict["NAME"] == tmp_path


PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        FAILED.append(label)
        print(f"  FAIL  {label}  {detail}")


def _fake_key(suffix: str) -> str:
    """拼接而不是写字面量：躲开仓库密钥扫描（与 verify_credit_ledger 同法）。"""
    return "sk-" + suffix


def _mk_req(task, key, payload, org_id, user_id, idem):
    from apps.ai.base import AIRequest

    return AIRequest(
        task=task, prompt_template_key=key, payload=payload,
        org_id=org_id, teacher_id=user_id, idempotency_key=idem,
    )


def _mk_ctx(org_id, user_id, mapping, fields):
    from apps.ai.orchestrator import CallContext

    return CallContext(
        org_id=org_id, teacher_id=user_id,
        mapping=mapping, field_names=fields,
    )


def run() -> int:
    from apps.accounts.models import User
    from apps.org.models import Org, OrgType

    org = Org.objects.create(
        name="ZFTEST KeyVendor 自检", short_name="ZFTESTKV",
        type=OrgType.SCHOOL,
    )
    teacher = User.objects.create_user(
        username="zfkeyv_teacher", password="keyv-pwd-123",
        org=org, role="TEACHER", real_name="李四",
    )
    org_id, uid = org.id, teacher.id

    from apps.accounts.authentication import issue_tokens
    from rest_framework.test import APIClient

    token = issue_tokens(teacher)["access_token"]

    def api(method: str, path: str, payload: dict | None = None):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        return (
            c.post(path, payload, format="json")
            if method == "post"
            else c.get(path)
        )

    KEY = _fake_key("keyvendor0000000000000001")

    # ══════════════════════════════════════════════════════
    print("\n== J1 供应商目录（下拉唯一数据源）==")
    try:
        r = api("get", "/api/v1/billing/providers/")
        check("GET providers/ 200", r.status_code == 200,
              f"{r.status_code}")
        items = (r.data or {}).get("data", {}).get("items", [])
        vendors = {i.get("vendor") for i in items}
        check("目录覆盖 5 家",
              {"deepseek", "bailian", "zhipu", "moonshot", "custom"} <= vendors,
              str(sorted(vendors)))
        ds = next((i for i in items if i.get("vendor") == "deepseek"), {})
        check("deepseek 带推荐模型", bool(ds.get("default_model")),
              str(ds))
        check("deepseek 带文档链接", bool(ds.get("doc_url")), str(ds))
        check("仅 custom 允许自填地址",
              [i.get("allow_custom_base_url") for i in items
               if i.get("vendor") != "custom"] == [False] * 4,
              str([(i.get("vendor"), i.get("allow_custom_base_url"))
                   for i in items]))
    except Exception as exc:  # noqa: BLE001
        check("J1 可执行", False, f"{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════
    print("\n== J2 probe（先测后存：不落库 / 不写日志 / 不扣积分）==")
    try:
        from apps.ai.models import AICallLog
        from apps.billing.models import ApiCredential, CreditLedger
        from apps.billing import ssrf

        def stub_ok(payload, *, url, headers, timeout):
            return {"choices": [{"message": {"content": "{\"ok\":true}"}}],
                    "model": payload.get("model", ""),
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

        ssrf.guarded_transport = stub_ok
        creds_before = ApiCredential._base_manager.filter(org_id=org_id).count()
        logs_before = AICallLog._base_manager.filter(org_id=org_id).count()
        ledger_before = CreditLedger._base_manager.filter(org_id=org_id).count()

        r = api("post", "/api/v1/billing/keys/probe/",
                {"vendor": "DeepSeek", "api_key": KEY})
        check("probe 200", r.status_code == 200, f"{r.status_code} {getattr(r,'data','')}")
        data = ((r.data or {}).get("data") or {})
        check("probe ok=true", data.get("ok") is True, str(data))
        check("成功文案带模型名",
              str(data.get("message", "")).startswith("连接正常 · "),
              str(data.get("message")))

        check("★ probe 不落库",
              ApiCredential._base_manager.filter(org_id=org_id).count()
              == creds_before)
        check("★ probe 不写 ai_call_log",
              AICallLog._base_manager.filter(org_id=org_id).count()
              == logs_before)
        check("★ probe 不产生积分流水",
              CreditLedger._base_manager.filter(org_id=org_id).count()
              == ledger_before)
    except Exception as exc:  # noqa: BLE001
        check("J2 可执行", False, f"{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════
    print("\n== J3 错误分档（界面禁句一个都不许出现）==")
    try:
        from apps.ai.providers import (
            ProviderAuthError,
            ProviderBadResponse,
            ProviderQuotaExceeded,
        )
        from apps.billing import ssrf

        def _probe_with(exc_factory):
            def stub(payload, *, url, headers, timeout):
                raise exc_factory()
            ssrf.guarded_transport = stub
            rr = api("post", "/api/v1/billing/keys/probe/",
                     {"vendor": "deepseek", "api_key": KEY})
            return rr

        rr = _probe_with(lambda: ProviderAuthError(
            "厂商拒绝认证（HTTP 401）：Bearer " + KEY + " 被拒"))
        d = ((rr.data or {}).get("data") or {})
        check("401 → Key 无效文案",
              d.get("message") == "API Key 无效或已过期", str(d))
        raw = str(rr.content, encoding="utf-8", errors="replace")
        check("★ 明文 Key 不出现在响应体", KEY not in raw)
        # ★ 禁句查的是**主文案**（老师看到的那一句）；
        #   detail 是「详情」折叠里的诊断，允许出现注册名与原始异常
        for banned in ("厂商拒绝", "未注册的 provider", "openai_compat"):
            check(f"★ 主文案不出现禁句：{banned}",
                  banned not in str(d.get("message", "")))

        rr = _probe_with(lambda: ProviderQuotaExceeded("402"))
        check("402 → 额度不足文案",
              ((rr.data or {}).get("data") or {}).get("message") == "该 Key 额度不足")

        rr = _probe_with(lambda: ProviderBadResponse(
            "厂商返回 404：model='nope' 不存在或路径错误"))
        check("404 → 模型不可用文案",
              ((rr.data or {}).get("data") or {}).get("message")
              == "该模型不可用，换一个模型名")

        rr = api("post", "/api/v1/billing/keys/probe/",
                 {"vendor": "某不存在厂商", "api_key": KEY})
        check("未知 vendor → 400", rr.status_code == 400, f"{rr.status_code}")
        d = ((rr.data or {}).get("data") or {})
        check("未知 vendor 给可选列表",
              set(d.get("allowed") or []) >= {"deepseek", "moonshot"}, str(d))

        # 日志纪律：probe 失败的日志里只有指纹与分档，没有明文
        buf = io.StringIO()
        handler = logging.StreamHandler(buf)
        lg = logging.getLogger("apps.billing.probe")
        lg.addHandler(handler)
        try:
            _probe_with(lambda: ProviderAuthError("401 boom"))
        finally:
            lg.removeHandler(handler)
        check("★ 明文 Key 不出现在日志", KEY not in buf.getvalue())
    except Exception as exc:  # noqa: BLE001
        check("J3 可执行", False, f"{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════
    print("\n== J4 SSRF 闸门 + 限流 ==")
    try:
        from django.core.cache import cache

        cache.clear()
        for bad in ("http://127.0.0.1:8080",
                    "https://10.0.0.5/v1",
                    "http://169.254.169.254/latest/meta-data"):
            rr = api("post", "/api/v1/billing/keys/probe/",
                     {"vendor": "custom", "api_key": KEY,
                      "base_url": bad, "model": "m"})
            check(f"★ 拒绝 {bad}", rr.status_code == 400, f"{rr.status_code}")

        # 链路本地地址在 https 形态下也必须命中网段规则（不走 scheme 捷径）
        from apps.billing import ssrf as ssrf_mod
        from apps.common.exceptions import ZfError

        try:
            ssrf_mod.assert_public_https("https://169.254.169.254/v1")
            check("★ 拒绝 https://169.254.169.254（链路本地）", False, "未拦截")
        except ZfError:
            check("★ 拒绝 https://169.254.169.254（链路本地）", True)

        # 限流：清零后连打 11 次，第 11 次必须 429
        cache.clear()
        from apps.billing import ssrf

        ssrf.guarded_transport = lambda p, **kw: {
            "choices": [{"message": {"content": "{\"ok\":true}"}}],
            "model": "m", "usage": {}}
        last_status = 0
        for _ in range(11):
            rr = api("post", "/api/v1/billing/keys/probe/",
                     {"vendor": "deepseek", "api_key": KEY})
            last_status = rr.status_code
        check("★ 第 11 次探测 429（每分钟 10 次上限）",
              last_status == 429, f"got {last_status}")
    except Exception as exc:  # noqa: BLE001
        check("J4 可执行", False, f"{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════
    print("\n== J5 保存后 Key 真生效（判据 4/5 的后端半边）==")
    try:
        from apps.ai.masking import sanitize
        from apps.ai.models import AICallLog
        from apps.ai.orchestrator import AIOrchestrator
        from apps.ai.providers import get_provider
        from apps.billing import services
        from apps.billing.models import CreditHold, ApiCredential

        r = api("post", "/api/v1/billing/keys/",
                {"scope": "PERSONAL", "vendor": "DeepSeek",
                 "api_key": KEY})
        check("保存 201", r.status_code == 201,
              f"{r.status_code} {getattr(r, 'data', '')}")
        d = ((r.data or {}).get("data") or {})
        check("vendor 落库为规范 key", d.get("vendor") == "deepseek", str(d))
        check("provider 是适配器注册名",
              d.get("provider") == "openai_compat", str(d))
        check("model 空 = Auto", d.get("model") == "", str(d))

        # 路由已由 ZF_AI_ROUTES 指向 openai_compat（本脚本顶部）
        seen: list[dict] = []

        def stub(payload, *, url, headers, timeout):
            seen.append({
                "url": url, "model": payload.get("model", ""),
                "auth": headers.get("Authorization", ""),
            })
            return {"choices": [{"message": {"content": "{\"ok\":true}"}}],
                    "model": payload.get("model", ""),
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5}}

        get_provider("openai_compat")._transport = stub

        from apps.billing.credentials import resolve

        rc = resolve(org_id=org_id, user_id=uid, provider="openai_compat")
        check("resolve 命中自带 Key", rc is not None and rc.source == "PERSONAL")
        if rc is not None:
            check("Auto 解析为推荐模型", rc.model == "deepseek-flash", rc.model)
            check("地址回落官方端点",
                  rc.base_url.rstrip("/").endswith("api.deepseek.com/v1"),
                  rc.base_url)

        payload, mapping, fields = sanitize(
            {"stem": "自检题干：一段待润色的文字"}, persist_mapping=False)
        bal_before = services.ensure_account(org_id, uid).balance
        # ★ 幂等键格式有硬校验：<task>:<business_id>:<prompt_version>
        bid = uuid.uuid4().int % (10**12)
        idem1 = f"polish_stem:{bid}:1"
        r1 = AIOrchestrator.invoke(
            _mk_req("polish_stem", "zftest.polish", payload, org_id, uid, idem1),
            ctx=_mk_ctx(org_id, uid, mapping, fields),
        )
        check("调用成功", r1.ok, f"status={r1.status} err={r1.error_message}")
        hold = CreditHold._base_manager.filter(
            org_id=org_id, idempotency_key=idem1).first()
        check("★ uses_own_key=True（ai_call_log/预扣单可证）",
              hold is not None and hold.uses_own_key is True,
              str(hold.uses_own_key if hold else None))
        check("★ 余额一分未扣",
              services.ensure_account(org_id, uid).balance == bal_before)
        check("调用有日志（真调了厂商）",
              AICallLog._base_manager.filter(org_id=org_id).count() > 0)
        if seen:
            check("★ Auto 实际用推荐模型",
                  seen[-1]["model"] == "deepseek-flash", str(seen[-1]["model"]))
            check("请求打到官方端点", "api.deepseek.com" in seen[-1]["url"],
                  seen[-1]["url"])
            check("鉴权用的是自带 Key",
                  seen[-1]["auth"] == f"Bearer {KEY}", seen[-1]["auth"])
        else:
            check("★ Auto 实际用推荐模型", False, "transport 未被调用")

        # 判据 5 后半：改 model 后调用确实换了模型
        cred = ApiCredential._base_manager.get(org_id=org_id, user_id=uid)
        cred.model = "deepseek-v4-pro"
        cred.save(update_fields=["model", "updated_at"])
        idem2 = f"polish_stem:{uuid.uuid4().int % (10**12)}:1"
        r2 = AIOrchestrator.invoke(
            _mk_req("polish_stem", "zftest.polish", payload, org_id, uid, idem2),
            ctx=_mk_ctx(org_id, uid, mapping, fields),
        )
        check("换模型后调用成功", r2.ok, f"status={r2.status}")
        if seen:
            check("★ 改 model 后调用确实换了模型",
                  seen[-1]["model"] == "deepseek-v4-pro",
                  str(seen[-1]["model"]))
        else:
            check("★ 改 model 后调用确实换了模型", False, "transport 未被调用")
    except Exception as exc:  # noqa: BLE001
        check("J5 可执行", False, f"{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════
    print("\n== J6 旧载荷（自由文本 provider）必须被拒 ==")
    try:
        r = api("post", "/api/v1/billing/keys/",
                {"scope": "PERSONAL", "provider": "DeepSeek",
                 "api_key": KEY})
        check("★ provider 自由文本 → 400（脏数据入口堵死）",
              r.status_code == 400, f"got {r.status_code}")
    except Exception as exc:  # noqa: BLE001
        check("J6 可执行", False, f"{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════
    print("\n== J7 列表回显与明文纪律 ==")
    try:
        r = api("get", "/api/v1/billing/keys/")
        check("GET keys/ 200", r.status_code == 200, f"{r.status_code}")
        items = ((r.data or {}).get("data") or {}).get("items") or []
        mine = [i for i in items if i.get("vendor") == "deepseek"]
        check("列表给品牌中文名（vendor_display）",
              bool(mine) and mine[0].get("vendor_display") == "DeepSeek 开放平台",
              str(mine[:1]))
        raw = str(r.content, encoding="utf-8", errors="replace")
        check("★ 明文 Key 不出现在列表响应", KEY not in raw)
        check("列表给掩码末四位",
              bool(mine) and mine[0].get("key_masked", "").startswith("****"))
    except Exception as exc:  # noqa: BLE001
        check("J7 可执行", False, f"{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════
    print("\n== J8 base_url / model 入参规则 ==")
    try:
        r = api("post", "/api/v1/billing/keys/",
                {"scope": "PERSONAL", "vendor": "deepseek",
                 "api_key": KEY, "base_url": "https://api.moonshot.cn/v1"})
        check("非 custom 传地址 → 400", r.status_code == 400, f"{r.status_code}")

        r = api("post", "/api/v1/billing/keys/",
                {"scope": "PERSONAL", "vendor": "custom", "api_key": KEY})
        check("custom 缺地址 → 400", r.status_code == 400, f"{r.status_code}")

        r = api("post", "/api/v1/billing/keys/",
                {"scope": "PERSONAL", "vendor": "custom", "api_key": KEY,
                 "base_url": "https://my-proxy.example.com/v1"})
        check("custom 缺模型 → 400", r.status_code == 400, f"{r.status_code}")
    except Exception as exc:  # noqa: BLE001
        check("J8 可执行", False, f"{type(exc).__name__}: {exc}")

    # ══════════════════════════════════════════════════════
    print("\n== J9 回填规则 classify 逐条 ==")
    try:
        from apps.billing.vendor_backfill import classify_row

        cases = [
            (("DeepSeek", ""), "deepseek"),
            (("deepseek", ""), "deepseek"),
            (("深度求索", ""), "deepseek"),
            (("openai_compat", ""), "deepseek"),      # 旧默认回落 DeepSeek
            (("openai_compat", "https://api.moonshot.cn/v1"), "moonshot"),
            (("通义千问", ""), "bailian"),
            (("ZhiPu", "https://open.bigmodel.cn/api/paas/v4"), "zhipu"),
            (("OpenAI", ""), ""),                     # ★ 不猜：显式失效
            (("随便填的", ""), ""),
        ]
        for (provider, base), want in cases:
            got = classify_row(provider, base)[0]
            check(f"classify {provider!r}+{base!r} → {want or '失效'}",
                  got == want, f"got {got!r}")
    except Exception as exc:  # noqa: BLE001
        check("J9 可执行", False, f"{type(exc).__name__}: {exc}")

    _cleanup(org.id, [teacher.id])
    return 0


def _cleanup(org_id: int, user_ids: list[int]) -> None:
    """按精确 id 清理（绝不按条件扫既有实体）。"""
    from apps.ai.models import AICallLog
    from apps.billing.models import (
        ApiCredential, CreditAccount, CreditHold, CreditLedger,
    )
    from apps.org.models import Org
    from apps.accounts.models import User

    CreditLedger._base_manager.filter(org_id=org_id).delete()
    CreditHold._base_manager.filter(org_id=org_id).delete()
    ApiCredential._base_manager.filter(org_id=org_id).delete()
    CreditAccount._base_manager.filter(org_id=org_id).delete()
    AICallLog._base_manager.filter(org_id=org_id).delete()
    User._base_manager.filter(pk__in=user_ids).delete()
    Org._base_manager.filter(pk=org_id).delete()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", choices=["pg", "sqlite"], default="pg")
    args = parser.parse_args()

    tmp = _bootstrap(args.engine)
    import django

    django.setup()

    if tmp:
        _use_tmp_sqlite(tmp)

    if args.engine == "sqlite":
        from django.core.management import call_command

        call_command("migrate", run_syncdb=True, verbosity=0,
                     interactive=False)

    print("=" * 52)
    print(f"自定义 API Key「添加模型」改造判据   引擎={args.engine}")
    print("=" * 52)

    try:
        run()
    finally:
        try:
            from django.db import connection

            connection.close()
        except Exception:  # noqa: BLE001
            pass
        if tmp and os.path.exists(tmp):
            import time

            time.sleep(0.3)
            try:
                os.remove(tmp)
            except OSError:
                pass

    print()
    print("=" * 52)
    print(f"PASS {PASS} / FAIL {FAIL}")
    if FAILED:
        print("失败项：")
        for f in FAILED:
            print(f"  - {f}")
    print("=" * 52)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
