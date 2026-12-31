#!/usr/bin/env python3
"""整库同步前后的云端 AI 凭据保护：backup / restore / check。

★★ 为什么需要它

    本地整库 dump 恢复到云端时，`api_credential.key_cipher` 是用**本机**
    `ZF_SECRET_KEK` 加密的，云端 KEK 不同 → 云端 `decrypt_secret` 全部失败 →
    `credentials.resolve()` 降级到平台环境变量 → 界面报
    「`openai_compat`（DeepSeek）未配置：缺少环境变量 ZF_AI_API_KEY」；
    `org.ai_config` 里的 credential_id 也指向本地行 id，导致机构共用模型
    （原文整理、入库一键求解）全部不可用。

★★ 用法（固定顺序，同步前一次、同步后一次）

    1) 同步前： python scripts/ai_credentials_sync.py backup
    2) …… 执行整库 dump → restore → 切库 ……
    3) 同步后： python scripts/ai_credentials_sync.py restore
    4) 验收：   python scripts/ai_credentials_sync.py check

    restore 做的事：
      · 删除云端库里所有「用当前 ZF_SECRET_KEK 解不开」的凭据行（＝本地同步带过来的旧密文）；
      · 用 backup 导出的明文经 `creds.upsert` 重新加密写入（保留原 scope/user/vendor/model/status/测试结论）；
      · 修复 `org.ai_config` 里所有 credential_id 引用：
          ① 锚点（org, scope, user, vendor）在备份里能对上 → 改指对应新行；
          ② 对不上但该机构在备份里恰有 1 条机构级凭据 → 回退到它并清空槽位 model（走 Auto）；
          ③ 仍无法决定 → 置空并告警，界面重新选择即可；
      · 校验每条重建凭据确实能解密。

    备份文件含 API Key 明文，默认写到 `.cache/credential-backup/`（已 gitignore），
    权限 600；restore 成功后默认自动删除（加 --keep-backup 可保留）。

★ 连接参数默认取云端生产（root@124.220.77.198 + ~/.ssh/root.pem），可用
  --host / --key / --remote-dir / --project / --service 或环境变量
  ZF_CLOUD_HOST / ZF_CLOUD_KEY 覆盖。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKER_PATH = Path(__file__).resolve().parent / "ai_credentials_worker.py"
BACKUP_DIR = ROOT / ".cache" / "credential-backup"

BEGIN = "__ZF_CRED_JSON_BEGIN__"
END = "__ZF_CRED_JSON_END__"
JSON_RE = re.compile(re.escape(BEGIN) + r"(.*?)" + re.escape(END), re.S)

DEFAULT_HOST = os.environ.get("ZF_CLOUD_HOST", "root@124.220.77.198")
DEFAULT_KEY = os.environ.get("ZF_CLOUD_KEY", str(Path.home() / ".ssh" / "root.pem"))


def _fail(msg: str, code: int = 1) -> "None":
    print(f"✗ {msg}", file=sys.stderr)
    raise SystemExit(code)


# ══════════════════════════════════════════════════════════════
#  远端执行（ssh → docker compose exec web python -）
# ══════════════════════════════════════════════════════════════


def _run_worker(
    args,
    mode: str,
    *,
    backup_b64: str | None = None,
    dry_run: bool = False,
    allow_empty: bool = False,
    timeout: int = 300,
) -> tuple[dict, int, str]:
    worker_src = WORKER_PATH.read_text(encoding="utf-8")
    prelude = ["import os as _sync_os", f"_sync_os.environ['ZF_CRED_MODE'] = {mode!r}"]
    if dry_run:
        prelude.append("_sync_os.environ['ZF_CRED_DRY_RUN'] = '1'")
    if allow_empty:
        prelude.append("_sync_os.environ['ZF_CRED_ALLOW_EMPTY'] = '1'")
    if backup_b64:
        prelude.append(f"_sync_os.environ['ZF_CRED_BACKUP_B64'] = {backup_b64!r}")
    # ★ prelude 必须插在 `from __future__ import annotations` 之后，否则语法错误
    future = "from __future__ import annotations\n"
    env_block = "\n".join(prelude) + "\n"
    if future in worker_src:
        head, tail = worker_src.split(future, 1)
        script = head + future + env_block + tail
    else:
        script = env_block + worker_src

    remote_cmd = (
        f"cd {shlex.quote(args.remote_dir)} && "
        f"docker compose -p {shlex.quote(args.project)} exec -T {shlex.quote(args.service)} python -"
    )
    cmd = [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
        "-i", args.key, args.host, remote_cmd,
    ]
    try:
        proc = subprocess.run(
            cmd, input=script.encode("utf-8"), capture_output=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        _fail(f"远端执行超时（{timeout}s）：{args.host} {mode}")
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    m = JSON_RE.search(out)
    if not m:
        tail_out = out.strip()[-1200:] or "（空）"
        tail_err = err.strip()[-1200:] or "（空）"
        _fail(
            f"云端未返回结构化结果（ssh exit={proc.returncode}）\n"
            f"--- stdout ---\n{tail_out}\n--- stderr ---\n{tail_err}"
        )
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError as exc:
        _fail(f"云端返回的 JSON 无法解析：{exc}")
    return data, proc.returncode, err


# ══════════════════════════════════════════════════════════════
#  展示辅助
# ══════════════════════════════════════════════════════════════


def _who(row: dict) -> str:
    scope = row.get("scope") or ""
    if scope == "PERSONAL":
        return f"个人 user={row.get('user_id')}"
    return "机构"


def _print_backup_summary(data: dict, saved: Path | None) -> None:
    creds_rows = data.get("credentials") or []
    skipped = data.get("skipped") or []
    print(f"云端凭据备份：{len(creds_rows)} 条可导出（KEK 来源 {data.get('kek_source')}）")
    for r in creds_rows:
        print(
            f"  #{r['id']:<4} {r['scope']:<8} {_who(r):<16} org={r['org_id']} "
            f"{r['vendor'] or '?':<10} model={r['model'] or 'Auto':<16} "
            f"****{r['key_last4']} {r['status']}"
        )
    if skipped:
        print(f"\n⚠ 有 {len(skipped)} 条云端凭据当前就解不开（不会进入备份）：", file=sys.stderr)
        for s in skipped:
            print(
                f"  #{s['id']} {s['scope']} {_who(s)} {s['vendor']} ****{s['key_last4']} — {s['error']}",
                file=sys.stderr,
            )
        print("  这通常说明上次同步后的 restore 还没跑；本备份只含可用的行。", file=sys.stderr)
    if saved is not None:
        print(f"\n备份已写入：{saved}")
        print("  ★ 文件含 API Key 明文，已设权限 600；restore 成功后会默认删除。")


def _print_restore_report(data: dict) -> None:
    dry = data.get("dry_run")
    print(f"模式：{'演练（dry-run，不改库）' if dry else '实际执行'}")
    print(f"备份生成时间：{data.get('backup_generated_at') or '未知'}")

    pruned = data.get("pruned") or []
    print(f"\n删除解不开的旧凭据：{len(pruned)} 条")
    for p in pruned:
        a = p["anchor"]
        print(
            f"  - #{p['id']:<4} {a['scope']:<8} {_who(a):<16} org={a['org_id']} "
            f"{a['vendor'] or '?':<10} ****{p.get('key_last4') or ''}"
        )

    kept = data.get("kept") or []
    if kept:
        print(f"\n保留可直接解密的凭据：{len(kept)} 条（云端 KEK 与本机一致？）")
        for k in kept:
            print(f"  = #{k['id']:<4} {k['scope']:<8} {_who(k):<16} {k['vendor'] or '?'} ****{k.get('key_last4') or ''}")

    rebuilt = data.get("rebuilt") or []
    print(f"\n从备份重建凭据：{len(rebuilt)} 条")
    for r in rebuilt:
        a = r["anchor"]
        print(
            f"  + #{r['old_id']:<4} → #{r['new_id']!s:<4} {a['scope']:<8} {_who(a):<16} "
            f"org={a['org_id']} {a['vendor'] or '?':<10} status={r.get('status') or '?'} "
            f"****{r.get('key_last4') or ''}"
        )

    failed = data.get("failed") or []
    if failed:
        print(f"\n✗ 重建失败：{len(failed)} 条")
        for f in failed:
            print(f"  # {f.get('old_id')} {f.get('anchor')} → {f.get('error')}")

    changes = data.get("config_changes") or []
    print(f"\n修复 org.ai_config 里的 credential_id 引用：{len(changes)} 处")
    for c in changes:
        extra = ""
        if c.get("model_cleared"):
            extra = f"（原槽位 model={c['model_cleared']} 已清空，走 Auto）"
        print(
            f"  org#{c['org_id']} {c['path']}：#{c['from']} → #{c['to']} [{c['how']}]{extra}"
        )

    verify = data.get("verify") or []
    if verify:
        bad = [v for v in verify if not v.get("decrypt_ok")]
        print(f"\n重建后解密校验：{len(verify) - len(bad)}/{len(verify)} 通过")
        for v in bad:
            print(f"  ✗ #{v['id']}：{v.get('error')}")

    warnings = data.get("warnings") or []
    if warnings:
        print("\n⚠ 提示")
        for w in warnings:
            print(f"  · {w}")

    if dry:
        print("\n（演练模式未写库。去掉 --dry-run 即实际执行。）")
    elif data.get("ok"):
        print("\n✓ restore 完成。建议接着跑：python scripts/ai_credentials_sync.py check")
    else:
        print("\n✗ restore 有未完成项，请看上面的失败/警告。", file=sys.stderr)


# ══════════════════════════════════════════════════════════════
#  子命令
# ══════════════════════════════════════════════════════════════


def cmd_backup(args) -> int:
    data, _rc, _err = _run_worker(args, "backup")
    if not data.get("ok"):
        _fail(f"云端备份失败：{data.get('error') or '未知错误'}")

    creds_rows = data.get("credentials") or []
    skipped = data.get("skipped") or []

    saved: Path | None = None
    if creds_rows or not skipped:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        saved = Path(args.out).expanduser() if args.out else (BACKUP_DIR / f"ai-credentials-{ts}.json")
        if not saved.is_absolute():
            saved = Path.cwd() / saved
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(saved, 0o600)
        except OSError:
            pass

    _print_backup_summary(data, saved)

    if not creds_rows and skipped:
        print(
            "\n✗ 云端没有任何可导出的凭据（全是解不开的旧密文）。"
            "若这是同步后状态，请先看云端日志并手工处理；本次未生成备份文件。",
            file=sys.stderr,
        )
        return 1
    return 0


def _pick_backup(path_arg: str | None) -> Path:
    if path_arg:
        p = Path(path_arg).expanduser()
        if not p.is_file():
            _fail(f"备份文件不存在：{p}")
        return p
    cands = sorted(BACKUP_DIR.glob("ai-credentials-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not cands:
        _fail("未找到备份文件，请先在同步前执行：python scripts/ai_credentials_sync.py backup")
    return cands[0]


def cmd_restore(args) -> int:
    path = _pick_backup(args.file)
    try:
        raw = path.read_text(encoding="utf-8")
        backup = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        _fail(f"读取备份文件失败：{path}：{exc}")

    creds_rows = backup.get("credentials") or []
    skipped = backup.get("skipped") or []

    # ── 新鲜度保护：防止拿过期备份覆盖掉同步后线下新加的凭据 ──
    gen_raw = backup.get("generated_at")
    if gen_raw:
        try:
            gen = datetime.fromisoformat(str(gen_raw))
            if gen.tzinfo is None:
                gen = gen.replace(tzinfo=timezone.utc)
            age_h = (datetime.now(timezone.utc) - gen).total_seconds() / 3600.0
            if age_h > args.max_age_hours and not args.force:
                _fail(
                    f"备份生成于 {gen_raw}（距今 {age_h:.1f} 小时，超过上限 {args.max_age_hours}h）。"
                    "如确认要用它恢复，加 --force（或重新 backup）。"
                )
        except ValueError:
            pass

    print(f"使用备份：{path}")
    print(f"  生成时间：{gen_raw or '未知'}，凭据 {len(creds_rows)} 条" + (f"，当时跳过 {len(skipped)} 条" if skipped else ""))
    if skipped:
        for s in skipped:
            print(f"  ⚠ 备份时已解不开：#{s['id']} {s['scope']} {s['vendor']} — {s.get('error')}")

    if not creds_rows and not args.allow_empty:
        _fail(
            "备份里没有任何凭据。restore 会删掉云端旧密文却无内容可重建；"
            "如确实要清掉旧凭据且不重建，请加 --allow-empty。"
        )

    data, _rc, _err = _run_worker(
        args, "restore",
        backup_b64=base64.b64encode(raw.encode("utf-8")).decode("ascii"),
        dry_run=args.dry_run,
        allow_empty=args.allow_empty,
    )
    if data.get("error"):
        _fail(f"云端 restore 失败：{data['error']}")

    print()
    _print_restore_report(data)
    ok = bool(data.get("ok"))
    if ok and not args.dry_run and not args.keep_backup:
        try:
            path.unlink()
            print(f"已删除备份文件（含明文 Key）：{path}")
        except OSError as exc:
            print(f"⚠ 备份文件未删掉，请手工删除：{path}（{exc}）", file=sys.stderr)
    elif ok and not args.dry_run:
        print(f"（--keep-backup：保留含明文 Key 的备份文件 {path}，用完请删）")
    return 0 if ok else 1


def cmd_check(args) -> int:
    data, _rc, _err = _run_worker(args, "check")
    if data.get("error"):
        _fail(f"云端 check 失败：{data['error']}")

    rows = data.get("credentials") or []
    issues = data.get("issues") or []
    print(f"云端凭据体检（KEK 来源 {data.get('kek_source')}）：{len(rows)} 条凭据")
    for r in rows:
        flag = "可解密 ✓" if r.get("decrypt_ok") else "✗ 解不开"
        print(
            f"  #{r['id']:<4} {r['scope']:<8} {_who(r):<16} org={r['org_id']} "
            f"{r['vendor'] or '?':<10} ****{r.get('key_last4') or ''} {flag}"
            + (f" — {r.get('error')}" if r.get("error") else "")
        )
    if issues:
        print(f"\n发现 {len(issues)} 个问题：")
        for it in issues:
            extra = ""
            if it.get("path"):
                extra = f" org#{it.get('org_id')} 路径 {it['path']}"
            print(f"  ✗ {it.get('kind')}{extra}：{json.dumps({k: v for k, v in it.items() if k not in ('kind', 'path', 'org_id')}, ensure_ascii=False)}")
        return 2
    print("\n✓ 没有发现解不开的凭据，也没有悬空的 credential_id 引用。")
    return 0


# ══════════════════════════════════════════════════════════════
#  CLI
# ══════════════════════════════════════════════════════════════


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="整库同步前后的云端 AI 凭据保护：backup / restore / check",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "典型顺序：\n"
            "  1) python scripts/ai_credentials_sync.py backup     # 同步前\n"
            "  2) ……整库 dump / restore / 切库……\n"
            "  3) python scripts/ai_credentials_sync.py restore    # 同步后\n"
            "  4) python scripts/ai_credentials_sync.py check      # 验收\n"
        ),
    )
    p.add_argument("--host", default=DEFAULT_HOST, help=f"云端 SSH 目标（默认 {DEFAULT_HOST}）")
    p.add_argument("--key", default=DEFAULT_KEY, help="SSH 私钥路径（默认 ~/.ssh/root.pem）")
    p.add_argument("--remote-dir", default="/opt/zhifou", help="云端 compose 所在目录（默认 /opt/zhifou）")
    p.add_argument("--project", default="zhifou", help="compose 项目名（默认 zhifou）")
    p.add_argument("--service", default="web", help="执行 python 的服务名（默认 web）")

    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("backup", help="同步前：导出云端可用凭据（明文，仅落本地受限文件）")
    b.add_argument("--out", default="", help="备份输出路径（默认 .cache/credential-backup/ai-credentials-<ts>.json）")
    b.set_defaults(func=cmd_backup)

    r = sub.add_parser("restore", help="同步后：删旧凭据 → 按备份重建 → 修 ai_config 引用")
    r.add_argument("--file", default="", help="备份文件（默认取 .cache/credential-backup/ 最新一份）")
    r.add_argument("--dry-run", action="store_true", help="只演练，不写库")
    r.add_argument("--allow-empty", action="store_true", help="允许空备份（只删不建，防误删用）")
    r.add_argument("--max-age-hours", type=float, default=24.0, help="备份最大允许时长（小时，默认 24）")
    r.add_argument("--force", action="store_true", help="忽略备份过期检查")
    r.add_argument("--keep-backup", action="store_true", help="restore 成功后不删除含明文 Key 的备份文件")
    r.set_defaults(func=cmd_restore)

    c = sub.add_parser("check", help="只读体检：解不开的凭据 / 悬空引用")
    c.set_defaults(func=cmd_check)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
