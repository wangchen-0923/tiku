# -*- coding: utf-8 -*-
"""整库同步后 AI 凭据「删旧重建 + 修复引用」的回归验证。

覆盖 `scripts/ai_credentials_worker.py`（由 `scripts/ai_credentials_sync.py`
restore 调用的同一份逻辑）：

  A. 备份 → 模拟同步带入「本机 KEK 加密、云端解不开」的密文 →
     dry-run 不改库 → 真实 restore：
       · 解不开的行被删；备份里的行按原锚点重建（新 id）；
       · DISABLED 状态、模型、测试结论随备份还原；
       · org.ai_config 的 credential_id 按锚点改指新 id（model 保留）；
       · 重建后 creds.resolve / resolve_by_id 可用，check 全绿。
  B. 锚点对不上 + 该机构备份里恰有 1 条 ACTIVE 机构级凭据 → 回退到它并清空槽位 model。
  C. 备份里没有可用机构级凭据 → 引用置空 + 告警，不瞎指。

★ 全程自建机构/教师/凭据，在事务里执行并 rollback，不依赖活库数据。
"""
from __future__ import annotations

import base64
import json
import os
import sys
import uuid

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\scripts")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1",
    "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou",
    "ZF_DB_USER": "zhifou",
    "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ.setdefault(k, v)

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.billing import crypto, credentials as creds  # noqa: E402
from apps.billing.models import ApiCredential, CredentialStatus  # noqa: E402
from apps.org.models import Org, OrgType  # noqa: E402
import ai_credentials_worker as worker  # noqa: E402

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  ✗ {name}  {detail}")


def section(title: str) -> None:
    print(f"\n── {title} ──")


def _make_bad_cipher() -> bytes:
    """用另一把随机 KEK 加密的密文：当前进程的 KEK 解不开。"""
    saved = os.environ.get("ZF_SECRET_KEK")
    os.environ["ZF_SECRET_KEK"] = crypto.make_kek()
    try:
        return crypto.encrypt_secret("sk-brought-from-local-000001")
    finally:
        if saved is None:
            os.environ.pop("ZF_SECRET_KEK", None)
        else:
            os.environ["ZF_SECRET_KEK"] = saved


def _set_backup(payload: dict) -> None:
    os.environ["ZF_CRED_BACKUP_B64"] = base64.b64encode(
        json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")


def _clear_env() -> None:
    for key in ("ZF_CRED_BACKUP_B64", "ZF_CRED_DRY_RUN", "ZF_CRED_ALLOW_EMPTY",
                "ZF_CRED_BACKUP_FILE", "ZF_CRED_MODE"):
        os.environ.pop(key, None)


def _solver_cfg(cid: int | None, model: str = "") -> dict:
    return {
        "multi_ai_enabled": True,
        "drawing_svg_enabled": True,
        "primary": {"credential_id": cid, "model": model},
        "reviewers": [{"credential_id": cid, "model": model}],
    }


tag = uuid.uuid4().hex[:6]
KEY_DS_ORG = "sk-cloud-org-deepseek-000001"
KEY_DS_PSN = "sk-cloud-personal-teacher-0002"
KEY_BL_ORG = "sk-cloud-org-bailian-000003"


# ══════════════════════════════════════════════════════════════
section("A. 同步后删旧重建 + 修复 ai_config 引用")
with transaction.atomic():
    org = Org.objects.create(name=f"ZFTEST 凭据同步 A {tag}", type=OrgType.SCHOOL)
    teacher = User.objects.create_user(
        username=f"zf_cred_t_{tag}", password="x", role=Role.TEACHER, org=org)
    c_ds_org = creds.upsert(
        org_id=org.id, user_id=None, scope="ORG", vendor="deepseek", api_key=KEY_DS_ORG)
    c_ds_psn = creds.upsert(
        org_id=org.id, user_id=teacher.id, scope="PERSONAL", vendor="deepseek", api_key=KEY_DS_PSN)
    c_bl_org = creds.upsert(
        org_id=org.id, user_id=None, scope="ORG", vendor="bailian", api_key=KEY_BL_ORG)
    creds.set_status(org_id=org.id, cred_id=c_ds_org.id, status=CredentialStatus.DISABLED)
    org.ai_config = {"ingest_ai_solver": _solver_cfg(c_bl_org.id, "qwen3.8-flash")}
    org.save(update_fields=["ai_config"])

    # ① 同步前备份（只留本机构的相关行，避免拿别的机构做断言）
    raw_backup = worker.do_backup()
    backup = {
        "generated_at": raw_backup["generated_at"],
        "credentials": [r for r in raw_backup["credentials"] if r["org_id"] == org.id],
    }
    check("A1 backup 导出本机构 3 条凭据", len(backup["credentials"]) == 3,
          str(len(backup["credentials"])))
    keys = {r["api_key"] for r in backup["credentials"]}
    check("A2 backup 明文 key 与原值一致",
          keys == {KEY_DS_ORG, KEY_DS_PSN, KEY_BL_ORG}, str(keys))
    check("A3 backup 的 DISABLED 状态被保留",
          [r["status"] for r in backup["credentials"] if r["vendor"] == "deepseek"
           and r["scope"] == "ORG"] == [CredentialStatus.DISABLED])

    # ② 模拟整库同步：密文换成云端解不开的（本机 KEK 加密）
    bad = _make_bad_cipher()
    ApiCredential.objects.filter(org_id=org.id).update(key_cipher=bad, key_last4="loc1")
    org.ai_config = {"ingest_ai_solver": _solver_cfg(c_bl_org.id, "qwen3.8-flash")}
    org.save(update_fields=["ai_config"])

    chk = worker.do_check()
    org_issues = [i for i in chk["issues"] if i.get("org_id") == org.id]
    check("A4 check 报出本机构 3 条解不开 + 引用问题",
          len([i for i in org_issues if i["kind"] == "undecryptable_credential"]) == 3
          and len([i for i in org_issues if i["kind"] == "ref_to_undecryptable_credential"]) == 2,
          json.dumps(org_issues, ensure_ascii=False))
    check("A5 有解不开凭据时 check.ok=False", not chk["ok"])

    # ③ dry-run：只演练
    _set_backup(backup)
    os.environ["ZF_CRED_DRY_RUN"] = "1"
    dry = worker.do_restore()
    os.environ.pop("ZF_CRED_DRY_RUN", None)
    dry_pruned = [p for p in dry["pruned"] if p["anchor"]["org_id"] == org.id]
    dry_rebuilt = [r for r in dry["rebuilt"] if r["anchor"]["org_id"] == org.id]
    check("A6 dry-run ok 且识别 3 条待删 / 3 条待重建",
          dry["ok"] and dry["dry_run"] and len(dry_pruned) == 3 and len(dry_rebuilt) == 3,
          f"{dry.get('ok')} pruned={len(dry_pruned)} rebuilt={len(dry_rebuilt)}")
    check("A7 dry-run 不改库（原 3 行 id 仍在且密文未变）",
          set(ApiCredential.objects.filter(org_id=org.id).values_list("id", flat=True))
          == {c_ds_org.id, c_ds_psn.id, c_bl_org.id})
    check("A8 dry-run 不改 ai_config",
          Org.objects.get(pk=org.id).ai_config["ingest_ai_solver"]["primary"]["credential_id"]
          == c_bl_org.id)

    # ④ 真实 restore
    res = worker.do_restore()
    check("A9 restore ok / failed 为空", res["ok"] and not res["failed"],
          json.dumps(res["failed"], ensure_ascii=False))
    check("A10 删掉本机构 3 条旧行、只重建备份里的 3 条",
          len([p for p in res["pruned"] if p["anchor"]["org_id"] == org.id]) == 3
          and len([r for r in res["rebuilt"] if r["anchor"]["org_id"] == org.id]) == 3,
          f"pruned={len(res['pruned'])} rebuilt={len(res['rebuilt'])}")
    after_rows = list(ApiCredential.objects.filter(org_id=org.id).order_by("id"))
    check("A11 重建后仍 3 条、旧 id 已不在",
          len(after_rows) == 3
          and not ({c_ds_org.id, c_ds_psn.id, c_bl_org.id} & {r.id for r in after_rows}))
    by_anchor = {(r.scope, r.vendor, r.user_id): r for r in after_rows}
    new_ds_org = by_anchor[("ORG", "deepseek", None)]
    new_ds_psn = by_anchor[("PERSONAL", "deepseek", teacher.id)]
    new_bl_org = by_anchor[("ORG", "bailian", None)]
    check("A12 DISABLED 状态随备份还原", new_ds_org.status == CredentialStatus.DISABLED,
          new_ds_org.status)
    check("A13 个人凭据仍挂在同一教师下、key 指纹一致",
          new_ds_psn.user_id == teacher.id
          and new_ds_psn.key_fingerprint == creds.fingerprint(KEY_DS_PSN),
          f"user={new_ds_psn.user_id} fp={new_ds_psn.key_fingerprint}")
    decrypted = {crypto.decrypt_secret(r.key_cipher) for r in after_rows}
    check("A14 重建后明文可被当前 KEK 解密且内容正确",
          decrypted == {KEY_DS_ORG, KEY_DS_PSN, KEY_BL_ORG}, str(decrypted))
    cfg = Org.objects.get(pk=org.id).ai_config["ingest_ai_solver"]
    check("A15 primary/reviewers 按锚点改指重建后的 bailian 新 id",
          cfg["primary"]["credential_id"] == new_bl_org.id
          and cfg["reviewers"][0]["credential_id"] == new_bl_org.id,
          json.dumps(cfg, ensure_ascii=False))
    check("A16 锚点命中时槽位 model 保留", cfg["primary"]["model"] == "qwen3.8-flash"
          and cfg["reviewers"][0]["model"] == "qwen3.8-flash", cfg["primary"]["model"])
    check("A17 verify 段全部 decrypt_ok",
          all(v["decrypt_ok"] for v in res["verify"] if v["id"] in {r.id for r in after_rows}))
    resolved = creds.resolve(org_id=org.id, user_id=teacher.id, provider="openai_compat")
    check("A18 restore 后 resolve 可用（个人优先 → 新个人凭据）",
          resolved is not None and resolved.credential_id == new_ds_psn.id
          and resolved.api_key == KEY_DS_PSN,
          str(resolved and (resolved.credential_id, resolved.source)))
    resolved_org = creds.resolve(org_id=org.id, user_id=None, provider="openai_compat")
    check("A19 无个人 Key 时 resolve 落到 ACTIVE 机构凭据（bailian）",
          resolved_org is not None and resolved_org.credential_id == new_bl_org.id,
          str(resolved_org and (resolved_org.credential_id, resolved_org.vendor)))
    chk2 = worker.do_check()
    check("A20 restore 后本机构无遗留 check 问题",
          not [i for i in chk2["issues"] if i.get("org_id") == org.id],
          json.dumps(chk2["issues"], ensure_ascii=False))

    _clear_env()
    transaction.set_rollback(True)


# ══════════════════════════════════════════════════════════════
section("B. 锚点对不上 → 回退到机构唯一 ACTIVE 机构级凭据（清空 model）")
with transaction.atomic():
    org_b = Org.objects.create(name=f"ZFTEST 凭据同步 B {tag}", type=OrgType.SCHOOL)
    teacher_b = User.objects.create_user(
        username=f"zf_cred_tb_{tag}", password="x", role=Role.TEACHER, org=org_b)
    c_b_ds = creds.upsert(
        org_id=org_b.id, user_id=None, scope="ORG", vendor="deepseek", api_key="sk-b-ds-0001")
    c_b_bl = creds.upsert(
        org_id=org_b.id, user_id=None, scope="ORG", vendor="bailian", api_key="sk-b-bl-0002")
    c_b_psn = creds.upsert(
        org_id=org_b.id, user_id=teacher_b.id, scope="PERSONAL", vendor="deepseek", api_key="sk-b-psn-0003")

    raw_b = worker.do_backup()
    # 云端备份里只有 deepseek 这一条机构级（bailian / 个人都不在备份里）
    backup_b = {
        "generated_at": raw_b["generated_at"],
        "credentials": [r for r in raw_b["credentials"]
                        if r["org_id"] == org_b.id and r["scope"] == "ORG"
                        and r["vendor"] == "deepseek"],
    }
    check("B1 备份仅 1 条 ACTIVE 机构级凭据",
          len(backup_b["credentials"]) == 1 and backup_b["credentials"][0]["status"] == "ACTIVE",
          json.dumps([(r["vendor"], r["status"]) for r in backup_b["credentials"]]))

    bad = _make_bad_cipher()
    ApiCredential.objects.filter(org_id=org_b.id).update(key_cipher=bad, key_last4="loc1")
    # 本地 ai_config 引用的 bailian 在备份里不存在 → 需回退
    org_b.ai_config = {"ingest_ai_solver": _solver_cfg(c_b_bl.id, "qwen3.8-flash")}
    org_b.save(update_fields=["ai_config"])

    _set_backup(backup_b)
    res_b = worker.do_restore()
    _clear_env()
    check("B2 restore ok", res_b["ok"] and not res_b["failed"], json.dumps(res_b["failed"], ensure_ascii=False))
    rebuilt_b = [r for r in res_b["rebuilt"] if r["anchor"]["org_id"] == org_b.id]
    check("B3 只重建备份里的 1 条，裁掉备份外的 bailian/个人行",
          len(rebuilt_b) == 1 and len([p for p in res_b["pruned"] if p["anchor"]["org_id"] == org_b.id]) == 3,
          f"rebuilt={len(rebuilt_b)}")
    new_ds_id = rebuilt_b[0]["new_id"]
    changes_b = [c for c in res_b["config_changes"] if c["org_id"] == org_b.id]
    check("B4 两处引用走 fallback_org 且指向新 deepseek 行",
          len(changes_b) == 2 and all(c["how"] == "fallback_org" and c["to"] == new_ds_id for c in changes_b),
          json.dumps(changes_b, ensure_ascii=False))
    cfg_b = Org.objects.get(pk=org_b.id).ai_config["ingest_ai_solver"]
    check("B5 fallback 后槽位 model 清空（vendor 变了不沿用旧模型名）",
          cfg_b["primary"]["model"] == "" and cfg_b["reviewers"][0]["model"] == ""
          and cfg_b["primary"]["credential_id"] == new_ds_id,
          json.dumps(cfg_b, ensure_ascii=False))

    transaction.set_rollback(True)


# ══════════════════════════════════════════════════════════════
section("C. 备份里没有可用机构级凭据 → 引用置空并告警")
with transaction.atomic():
    org_c = Org.objects.create(name=f"ZFTEST 凭据同步 C {tag}", type=OrgType.SCHOOL)
    c_c_ds = creds.upsert(
        org_id=org_c.id, user_id=None, scope="ORG", vendor="deepseek", api_key="sk-c-ds-0001")
    # 只有 DISABLED 的机构级凭据：不能作为回退候选
    creds.set_status(org_id=org_c.id, cred_id=c_c_ds.id, status=CredentialStatus.DISABLED)
    raw_c = worker.do_backup()
    backup_c = {
        "generated_at": raw_c["generated_at"],
        "credentials": [r for r in raw_c["credentials"] if r["org_id"] == org_c.id],
    }
    check("C1 备份里机构级凭据是 DISABLED",
          [r["status"] for r in backup_c["credentials"]] == [CredentialStatus.DISABLED])

    bad = _make_bad_cipher()
    ApiCredential.objects.filter(org_id=org_c.id).update(key_cipher=bad, key_last4="loc1")
    org_c.ai_config = {"ingest_ai_solver": _solver_cfg(c_c_ds.id, "deepseek-flash")}
    org_c.save(update_fields=["ai_config"])

    _set_backup(backup_c)
    res_c = worker.do_restore()
    _clear_env()
    changes_c = [c for c in res_c["config_changes"] if c["org_id"] == org_c.id]
    check("C2 不能回退到 DISABLED 凭据 → 引用置空",
          res_c["ok"] and len(changes_c) == 2
          and all(c["how"] == "cleared" and c["to"] is None for c in changes_c),
          json.dumps(changes_c, ensure_ascii=False))
    cfg_c = Org.objects.get(pk=org_c.id).ai_config["ingest_ai_solver"]
    check("C3 ai_config 的 credential_id / model 均已清空",
          cfg_c["primary"]["credential_id"] is None and cfg_c["primary"]["model"] == ""
          and cfg_c["reviewers"][0]["credential_id"] is None,
          json.dumps(cfg_c, ensure_ascii=False))
    check("C4 留下了可读告警（供人工重选）",
          any("无法自动回退" in w for w in res_c["warnings"]), json.dumps(res_c["warnings"], ensure_ascii=False))

    transaction.set_rollback(True)


# ══════════════════════════════════════════════════════════════
print("\n" + "=" * 72)
print(f"AI 凭据同步回归：通过 {PASS} 项，失败 {FAIL} 项")
if FAILED:
    print("FAIL:")
    for n in FAILED:
        print("  -", n)
print("=" * 72)
sys.exit(1 if FAIL else 0)
