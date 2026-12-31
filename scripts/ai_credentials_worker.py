"""整库同步前后的云端 AI 凭据保护（Django 侧执行体）。

由 `scripts/ai_credentials_sync.py` 通过 ssh 把本文件源码喂给云端 web 容器执行：

    docker compose -p zhifou exec -T web python -

也支持在本机直接运行（用于验证逻辑）：

    ZF_CRED_MODE=check DJANGO_SETTINGS_MODULE=zhifou.settings.local python scripts/ai_credentials_worker.py

★★ 背景（为什么会「机构共用模型不可用」）：

    本地整库 dump 恢复到云端时，`api_credential.key_cipher` 是用**本机**
    `ZF_SECRET_KEK` 加密的，云端 KEK 不同 → 云端 `decrypt_secret` 全部失败 →
    `credentials.resolve()` 降级到平台环境变量 → 报「缺少 ZF_AI_API_KEY」。
    同时 `org.ai_config` 里的 credential_id 也指向本地行 id。

三个模式（环境变量 `ZF_CRED_MODE`）：

    backup   导出云端当前**能解密**的凭据（含明文 key）+ 跳过解不开的行
    restore  删除当前解不开的凭据行 → 用备份明文重建 → 修复 org.ai_config 引用 → 校验
    check    只读体检：是否存在解不开的凭据 / 悬空引用

环境变量：
    ZF_CRED_MODE           backup | restore | check
    ZF_CRED_DRY_RUN        restore：1 = 只演练不落库
    ZF_CRED_ALLOW_EMPTY    restore：1 = 允许空备份（默认拒绝，防误删）
    ZF_CRED_BACKUP_B64     restore：备份 JSON 的 base64（优先）
    ZF_CRED_BACKUP_FILE    restore：备份 JSON 路径

★ 结果以 `__ZF_CRED_JSON_BEGIN__{...}__ZF_CRED_JSON_END__` 单行包裹输出到 stdout，
  本地驱动脚本按标记提取；Django 日志 / warnings 走 stderr，互不干扰。
★ 退出码：0 = ok；2 = 有失败/有问题（报告仍会输出）。
"""

from __future__ import annotations

import base64
import json
import os
import sys

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.serverprod")
# 云端容器里源码在 /app；本机跑时靠 PYTHONPATH 提供 server 目录
if os.path.isdir("/app") and "/app" not in sys.path:
    sys.path.insert(0, "/app")

import django  # noqa: E402

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.db import transaction  # noqa: E402
from django.utils import timezone  # noqa: E402
from django.utils.dateparse import parse_datetime  # noqa: E402

from apps.billing import crypto, credentials as creds  # noqa: E402
from apps.billing.models import (  # noqa: E402
    ApiCredential,
    CredentialScope,
    CredentialStatus,
)
from apps.org.models import Org  # noqa: E402

BEGIN = "__ZF_CRED_JSON_BEGIN__"
END = "__ZF_CRED_JSON_END__"


def emit(payload: dict) -> None:
    sys.stdout.write(BEGIN + json.dumps(payload, ensure_ascii=False, default=str) + END + "\n")
    sys.stdout.flush()


# ══════════════════════════════════════════════════════════════
#  通用小工具
# ══════════════════════════════════════════════════════════════


def _decrypt_status(cred: ApiCredential) -> tuple[bool, str]:
    try:
        crypto.decrypt_secret(cred.key_cipher)
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def _anchor(cred_or_row) -> dict:
    """凭据的「身份锚点」——upsert 的唯一键（org + scope + user + vendor）。"""
    if isinstance(cred_or_row, ApiCredential):
        org_id = cred_or_row.org_id
        scope = cred_or_row.scope
        user_id = cred_or_row.user_id
        vendor = cred_or_row.vendor or ""
    else:
        org_id = int(cred_or_row["org_id"])
        scope = cred_or_row["scope"]
        user_id = cred_or_row.get("user_id")
        vendor = cred_or_row.get("vendor") or ""
    if scope != CredentialScope.PERSONAL:
        user_id = None
    return {"org_id": org_id, "scope": scope, "user_id": user_id, "vendor": vendor}


def _anchor_key(anchor: dict) -> tuple:
    return (anchor["org_id"], anchor["scope"], anchor["user_id"], anchor["vendor"])


def _collect_refs(node, path: str = "") -> list[tuple[str, int]]:
    """递归收集 ai_config 中所有 credential_id 引用 → [(路径, 整数 id)]。"""
    refs: list[tuple[str, int]] = []
    if isinstance(node, dict):
        for k, v in node.items():
            p = f"{path}.{k}" if path else str(k)
            if k == "credential_id" and v not in (None, "", 0):
                try:
                    refs.append((p, int(v)))
                except (TypeError, ValueError):
                    pass
            elif isinstance(v, (dict, list)):
                refs.extend(_collect_refs(v, p))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            if isinstance(v, (dict, list)):
                refs.extend(_collect_refs(v, f"{path}[{i}]"))
    return refs


def _load_backup() -> dict | None:
    b64 = (os.environ.get("ZF_CRED_BACKUP_B64") or "").strip()
    path = (os.environ.get("ZF_CRED_BACKUP_FILE") or "").strip()
    if b64:
        return json.loads(base64.b64decode(b64).decode("utf-8"))
    if path:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    return None


def _parse_dt(value):
    if not value:
        return None
    if hasattr(value, "isoformat"):
        return value
    try:
        return parse_datetime(str(value))
    except Exception:  # noqa: BLE001
        return None


# ══════════════════════════════════════════════════════════════
#  backup
# ══════════════════════════════════════════════════════════════


def do_backup() -> dict:
    rows = list(ApiCredential.objects.all().order_by("id"))
    exported: list[dict] = []
    skipped: list[dict] = []
    for c in rows:
        ok, err = _decrypt_status(c)
        if not ok:
            skipped.append({
                "id": c.id,
                "org_id": c.org_id,
                "user_id": c.user_id,
                "scope": c.scope,
                "vendor": c.vendor or "",
                "key_last4": c.key_last4,
                "error": err,
            })
            continue
        key = crypto.decrypt_secret(c.key_cipher)
        exported.append({
            "id": c.id,
            "org_id": c.org_id,
            "user_id": c.user_id,
            "scope": c.scope,
            "vendor": c.vendor or "",
            "provider": c.provider,
            "base_url": c.base_url or "",
            "model": c.model or "",
            "status": c.status,
            "api_key": key,
            "key_last4": c.key_last4,
            "key_fingerprint": c.key_fingerprint,
            "last_tested_at": c.last_tested_at.isoformat() if c.last_tested_at else None,
            "last_test_ok": c.last_test_ok,
            "last_test_message": c.last_test_message or "",
        })
    return {
        "ok": True,
        "mode": "backup",
        "generated_at": timezone.now().isoformat(),
        "kek_source": crypto.kek_source(),
        "credentials": exported,
        "skipped": skipped,
    }


# ══════════════════════════════════════════════════════════════
#  check
# ══════════════════════════════════════════════════════════════


def do_check() -> dict:
    rows = list(ApiCredential.objects.all().order_by("id"))
    by_id: dict[int, dict] = {}
    issues: list[dict] = []
    for c in rows:
        ok, err = _decrypt_status(c)
        by_id[c.id] = {
            "id": c.id,
            "org_id": c.org_id,
            "user_id": c.user_id,
            "scope": c.scope,
            "vendor": c.vendor or "",
            "model": c.model or "",
            "status": c.status,
            "key_last4": c.key_last4,
            "decrypt_ok": ok,
            "error": err,
        }
        if not ok:
            issues.append({
                "kind": "undecryptable_credential",
                "id": c.id,
                "org_id": c.org_id,
                "scope": c.scope,
                "vendor": c.vendor or "",
                "error": err,
            })

    for org in Org.objects.all().order_by("id"):
        if not isinstance(org.ai_config, dict):
            continue
        for path, cid in _collect_refs(org.ai_config):
            row = by_id.get(cid)
            if row is None:
                issues.append({
                    "kind": "dangling_credential_ref",
                    "org_id": org.id,
                    "path": path,
                    "credential_id": cid,
                })
            elif not row["decrypt_ok"]:
                issues.append({
                    "kind": "ref_to_undecryptable_credential",
                    "org_id": org.id,
                    "path": path,
                    "credential_id": cid,
                })
            elif row["status"] != CredentialStatus.ACTIVE:
                issues.append({
                    "kind": "ref_to_disabled_credential",
                    "org_id": org.id,
                    "path": path,
                    "credential_id": cid,
                })

    return {
        "ok": not issues,
        "mode": "check",
        "kek_source": crypto.kek_source(),
        "credentials": list(by_id.values()),
        "issues": issues,
    }


# ══════════════════════════════════════════════════════════════
#  restore
# ══════════════════════════════════════════════════════════════


def do_restore() -> dict:
    dry_run = (os.environ.get("ZF_CRED_DRY_RUN") or "").strip() in ("1", "true", "yes")
    allow_empty = (os.environ.get("ZF_CRED_ALLOW_EMPTY") or "").strip() in ("1", "true", "yes")

    backup = _load_backup()
    if backup is None:
        return {"ok": False, "mode": "restore", "error": "缺少备份数据（ZF_CRED_BACKUP_B64 / ZF_CRED_BACKUP_FILE 均未提供）"}
    backup_rows = list(backup.get("credentials") or [])
    if not backup_rows and not allow_empty:
        return {
            "ok": False,
            "mode": "restore",
            "error": "备份里没有任何凭据，拒绝执行（如确实要删除旧凭据且不重建，请加 --allow-empty）",
        }

    result: dict = {
        "ok": True,
        "mode": "restore",
        "dry_run": dry_run,
        "backup_generated_at": backup.get("generated_at"),
        "pruned": [],
        "kept": [],
        "rebuilt": [],
        "failed": [],
        "config_changes": [],
        "warnings": [],
        "verify": [],
    }
    User = get_user_model()

    with transaction.atomic():
        # ── 1. 找出解不开的行（本地 KEK 密文）并删除 ──────────────
        rows = list(ApiCredential.objects.all().order_by("id"))
        deleted_anchor: dict[int, dict] = {}
        kept_rows: dict[int, ApiCredential] = {}
        for c in rows:
            ok, err = _decrypt_status(c)
            if ok:
                kept_rows[c.id] = c
                result["kept"].append({
                    "id": c.id, "scope": c.scope, "user_id": c.user_id,
                    "vendor": c.vendor or "", "key_last4": c.key_last4,
                })
                continue
            a = _anchor(c)
            deleted_anchor[c.id] = a
            result["pruned"].append({
                "id": c.id, "anchor": a, "key_last4": c.key_last4, "error": err,
            })

        if not dry_run and deleted_anchor:
            ApiCredential.objects.filter(id__in=list(deleted_anchor.keys())).delete()

        # ── 2. 按备份重建 ────────────────────────────────────────
        backup_by_anchor: dict[tuple, dict] = {}
        backup_by_id: dict[int, dict] = {}
        org_level_backups: dict[int, list[dict]] = {}
        for row in backup_rows:
            a = _anchor(row)
            key = _anchor_key(a)
            if key in backup_by_anchor:
                result["warnings"].append(
                    f"备份中存在重复锚点 {a}，只重建第一条（old_id={backup_by_anchor[key].get('id')}，忽略 {row.get('id')}）"
                )
                continue
            backup_by_anchor[key] = row
            backup_by_id[int(row["id"])] = row
            if a["scope"] == CredentialScope.ORG:
                # ★ 只把 ACTIVE 的机构级凭据算作可回退候选：回退到一条停用的
                #   凭据，槽位 resolve_by_id 仍会失败（它要求 ACTIVE）
                if (row.get("status") or CredentialStatus.ACTIVE) == CredentialStatus.ACTIVE:
                    org_level_backups.setdefault(a["org_id"], []).append(row)

        old_to_new: dict[int, int | str] = {}
        for row in backup_rows:
            old_id = int(row["id"])
            a = _anchor(row)
            try:
                if not Org.objects.filter(pk=a["org_id"]).exists():
                    raise ValueError(f"机构 #{a['org_id']} 不存在（本地库没同步过去？）")
                if a["scope"] == CredentialScope.PERSONAL and not User.objects.filter(pk=a["user_id"]).exists():
                    raise ValueError(f"用户 #{a['user_id']} 不存在")
                if dry_run:
                    # 同锚点现存可解密行 → id 不变；否则只标记将新建
                    new_id: int | str = "<new>"
                    if new_id == "<new>":
                        for rid, crow in kept_rows.items():
                            if _anchor_key(_anchor(crow)) == _anchor_key(a):
                                new_id = rid
                                break
                else:
                    with transaction.atomic():
                        cred = creds.upsert(
                            org_id=a["org_id"],
                            user_id=a["user_id"],
                            scope=a["scope"],
                            vendor=a["vendor"],
                            api_key=row.get("api_key") or "",
                            base_url=row.get("base_url") or "",
                            model=row.get("model") or "",
                        )
                        new_id = cred.id
                        updates: dict = {}
                        if row.get("status") and row["status"] != cred.status:
                            updates["status"] = row["status"]
                        tested_at = _parse_dt(row.get("last_tested_at"))
                        if tested_at is not None:
                            updates["last_tested_at"] = tested_at
                        if row.get("last_test_ok") is not None:
                            updates["last_test_ok"] = row["last_test_ok"]
                        if row.get("last_test_message"):
                            updates["last_test_message"] = str(row["last_test_message"])[:300]
                        if updates:
                            updates["updated_at"] = timezone.now()
                            ApiCredential.objects.filter(pk=new_id).update(**updates)
                old_to_new[old_id] = new_id
                result["rebuilt"].append({
                    "old_id": old_id, "new_id": new_id, "anchor": a,
                    "status": row.get("status") or "", "key_last4": row.get("key_last4") or "",
                })
            except Exception as exc:  # noqa: BLE001
                result["failed"].append({
                    "old_id": old_id, "anchor": a, "error": f"{type(exc).__name__}: {exc}",
                })

        # 当前库里的有效行 id（删除后 / 重建后）及状态
        if dry_run:
            live_status = {cid: c.status for cid, c in kept_rows.items()}
            for row in backup_rows:
                nid = old_to_new.get(int(row["id"]))
                if isinstance(nid, int):
                    live_status[nid] = row.get("status") or CredentialStatus.ACTIVE
        else:
            live_status = dict(ApiCredential.objects.values_list("id", "status"))
        live_ids = set(live_status.keys())

        # ── 3. 修复 org.ai_config 里的 credential_id 引用 ─────────
        for org in Org.objects.all().order_by("id"):
            cfg = org.ai_config
            if not isinstance(cfg, dict) or not cfg:
                continue
            org_changes: list[dict] = []

            def _new_id_of(row: dict) -> int | str | None:
                return old_to_new.get(int(row["id"]))

            def _is_active(row: dict) -> bool:
                """按重建后的实际状态判定；★ 指向停用凭据的槽位 resolve_by_id 会失败，
                所以不算「修好了」，要继续走回退。"""
                st = row.get("status") or CredentialStatus.ACTIVE
                nid = _new_id_of(row)
                if isinstance(nid, int):
                    st = live_status.get(nid, st)
                return st == CredentialStatus.ACTIVE

            def _fallback(org_id: int, cid: int) -> tuple[int | str | None, str, bool]:
                cands = org_level_backups.get(org_id) or []
                if len(cands) == 1:
                    return _new_id_of(cands[0]), "fallback_org", True
                if len(cands) > 1:
                    return None, "fallback_ambiguous", True
                return None, "cleared", True

            def _resolve(cid: int) -> tuple[int | str | None, str, bool]:
                # 先看是不是「被删掉的本地镜像行」——ai_config 里写的本来就是当前库的行 id
                if cid in deleted_anchor:
                    a = deleted_anchor[cid]
                    hit = backup_by_anchor.get(_anchor_key(a))
                    if hit is not None and _is_active(hit):
                        return _new_id_of(hit), "anchor", False
                    return _fallback(org.id, cid)
                # 备份里的旧 id（云端同步前原有的引用）
                if cid in backup_by_id:
                    row = backup_by_id[cid]
                    if _is_active(row):
                        return _new_id_of(row), "by_backup_id", False
                    return _fallback(org.id, cid)
                # 现存且可解密的行（须为 ACTIVE 才算有效）
                if cid in live_ids:
                    if live_status.get(cid) == CredentialStatus.ACTIVE:
                        return cid, "unchanged", False
                    return _fallback(org.id, cid)
                # 悬空引用
                return _fallback(org.id, cid)

            def _walk(node, path: str):
                if isinstance(node, dict):
                    new = dict(node)
                    if new.get("credential_id") not in (None, "", 0):
                        try:
                            cid = int(new["credential_id"])
                        except (TypeError, ValueError):
                            cid = None
                        if cid is not None:
                            new_cid, how, clear_model = _resolve(cid)
                            if new_cid != cid or clear_model:
                                rec = {
                                    "org_id": org.id, "path": f"{path}.credential_id" if path else "credential_id",
                                    "from": cid, "to": new_cid, "how": how,
                                }
                                if clear_model and "model" in new:
                                    rec["model_cleared"] = new.get("model") or ""
                                    new["model"] = ""
                                if how in ("fallback_ambiguous", "cleared"):
                                    result["warnings"].append(
                                        f"org#{org.id} 的 {rec['path']} 引用了失效凭据 #{cid}，且无法自动回退（{how}），已置空，请在界面重新选择"
                                    )
                                org_changes.append(rec)
                                new["credential_id"] = new_cid
                    for k, v in list(new.items()):
                        if isinstance(v, (dict, list)):
                            new[k] = _walk(v, f"{path}.{k}" if path else str(k))
                    return new
                if isinstance(node, list):
                    return [_walk(v, f"{path}[{i}]") for i, v in enumerate(node)]
                return node

            new_cfg = {
                k: (_walk(v, k) if isinstance(v, (dict, list)) else v)
                for k, v in cfg.items()
            }
            if org_changes:
                result["config_changes"].extend(org_changes)
                if not dry_run:
                    org.ai_config = new_cfg
                    org.save(update_fields=["ai_config"])

        # ── 4. 校验重建结果可解密 ─────────────────────────────────
        if not dry_run:
            for item in result["rebuilt"]:
                c = ApiCredential.objects.filter(pk=item["new_id"]).first()
                if c is None:
                    result["verify"].append({"id": item["new_id"], "decrypt_ok": False, "error": "重建后查不到行"})
                    result["ok"] = False
                    continue
                ok, err = _decrypt_status(c)
                result["verify"].append({"id": c.id, "decrypt_ok": ok, "error": err})
                if not ok:
                    result["ok"] = False

        if dry_run:
            transaction.set_rollback(True)

    if result["failed"]:
        result["ok"] = False
    return result


# ══════════════════════════════════════════════════════════════
#  入口
# ══════════════════════════════════════════════════════════════


def main() -> int:
    mode = (os.environ.get("ZF_CRED_MODE") or "").strip().lower()
    if mode == "backup":
        out = do_backup()
    elif mode == "restore":
        out = do_restore()
    elif mode == "check":
        out = do_check()
    else:
        emit({"ok": False, "error": f"未知 ZF_CRED_MODE: {mode!r}"})
        return 2
    emit(out)
    return 0 if out.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
