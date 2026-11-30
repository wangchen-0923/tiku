"""清掉审计 `before`/`after` 快照里的**学生个人身份信息**（V-145）。

★★ 为什么需要它（2026-11-07）：

  `OrgService.remove_roster_student()` 写审计时把学生姓名放进了快照：

      before = {"status": cs.status, "name": cs.name}   # ← name 是 PII

  而 `target_type='org.ClassroomStudent'` + `target_id` 已经能**唯一**
  定位到那一行 —— 姓名是纯冗余。审计的保留期远长于业务数据、且
  `/audit/*` 对本机构管理员可读，所以这是全项目唯一一条真实的
  PII 长期留存路径。

  实测（`scripts/verify_acceptance_resilience_perf_security.py` A29）：
  **36 行**全部是 `action='org.classroom_change'` / `reason='学生转出'`，
  命中字段只有 `before`，泄露的只有姓名（学号 / 手机号 0 条）。
  而且这个数字**每跑一次验收脚本就长一截** —— 脚本每跑一次就转出一个学生。

★★ 为什么改代码不够：

  代码只对**之后**写入的行生效，库里**已经存着**的快照不会自己变干净，
  A29 会一直红。这和「派生数据修复必须配一次重算」是同一类问题。

★★ 关于「审计只增不改」这条铁律：

  `AuditLog` 确实没有 update 入口、也没有软删除 —— 那是为了防**篡改
  语义**（谁改了什么、什么时候改的）。本脚本只做一件事：**删掉多余的
  PII 键**，不删行、不改 `action`/`target`/`reason`/时间戳。
  换句话说：被改的不是「审计结论」，而是「结论里多抄的一份隐私」。
  这也是唯一被允许的例外，脚本里会把每一处改动打印出来。

★ 清理口径与 A29 判据**严格同源**（同一个关键词集合）：

      名册姓名 ∪ 名册学号 ∪ 账号手机号（按机构 1 取，与判据一致）

  所以判据报多少行，本脚本就应该清多少行 —— 清完再跑判据应当归零。
  如果两者对不上，说明判据或脚本有一边口径漂了，此时**不要**只管清。

用法::

    python scripts/fix_audit_pii.py                # 只看会动哪些（默认 dry-run）
    python scripts/fix_audit_pii.py --apply        # 真写
    python scripts/fix_audit_pii.py --org 1        # 指定机构（默认 1）

★ 不打印任何明文（姓名/学号/手机号一个都不打），只打印「哪一行的哪个
  字段的哪个键」。否则这个脚本本身就成了 PII 载体。
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ["ZF_CACHE"] = "locmem"
# ★ 端口必须显式给 15433（settings 默认 5432 是**别的项目**的库）。
os.environ["ZF_DB_HOST"] = "127.0.0.1"
os.environ["ZF_DB_PORT"] = "15433"
os.environ["ZF_DB_NAME"] = "zhifou"
os.environ["ZF_DB_USER"] = "zhifou"
os.environ["ZF_DB_PASSWORD"] = "zhifou"
os.environ.pop("ZF_DB_ENGINE", None)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from apps.accounts.models import User  # noqa: E402
from apps.audit.models import AuditLog  # noqa: E402
from apps.org.models import ClassroomStudent  # noqa: E402

#: 快照里**结构上**就是 PII 的键名。**只在「学生身份行」上**才无条件删：
#: 教职工账号（`accounts.User`）的 `name` 是审计必需的溯源信息 —— 谁被改了什么，
#: 删了就变成「改了某个不知名账号」。★ 第一版对全表盲删，dry-run 报出 1002 行
#: （判据只有 36 行），差的那 966 行全是账号改名与账号手机号，属于**误伤**。
PII_KEYS = frozenset({
    "name", "student_name", "real_name", "full_name",
    "student_no", "phone", "mobile", "id_card", "email",
})

#: 「学生身份行」的 `target_type`。只有这些行上的快照才代表学生个人。
STUDENT_TARGET_TYPES = frozenset({
    "org.ClassroomStudent",
    "org.classroomstudent",
})

#: 参与扫描与改写的快照字段。
SNAP_FIELDS = ("before", "after")

#: 只做**报告**、不动的字段：这些是审计本身的元数据，改它们等于改审计。
REPORT_ONLY_FIELDS = ("reason", "user_agent", "ip")


def _keywords(org_id: int) -> tuple[set[str], dict[str, int]]:
    """取 PII 关键词集合（与 A29 判据同口径）及其构成。"""
    names = {
        str(n).strip()
        for n in ClassroomStudent.objects.for_org(org_id).values_list("name", flat=True)
        if n and str(n).strip()
    }
    nos = {
        str(s).strip()
        for s in ClassroomStudent.objects.for_org(org_id).values_list("student_no", flat=True)
        if s and str(s).strip()
    }
    phones = {
        str(p).strip()
        for p in User._base_manager.values_list("phone", flat=True)
        if p and str(p).strip()
    }
    # ★ 单字姓名（如「李雷」拆出的单字不成立，但**单字姓名**确实存在）
    #   会把大量正常文本误判成命中。这里不排斥单字，因为判据也没排斥 ——
    #   两边口径必须一致，否则清完判据还红。
    return names | nos | phones, {"姓名": len(names), "学号": len(nos), "手机": len(phones)}


def _hit_keys(snap: dict, kw: set[str], *, student_row: bool) -> list[str]:
    """返回该快照里**应当删除**的键。

    ★ 两条口径，缺一不可：

      1. **值命中关键词**（与 A29 判据同源）—— 这是「清完判据能归零」的保证；
      2. **学生身份行上的 PII 键名**无条件删 —— 兜底：刚改过名的学生，
         旧姓名不在当前关键词集合里，靠值匹配会漏。**只在学生行上生效**，
         否则会误伤教职工账号的姓名（审计溯源必需）。
    """
    drop: list[str] = []
    for k, v in snap.items():
        if student_row and k in PII_KEYS:
            drop.append(k)
            continue
        if v is None:
            continue
        text = json.dumps(v, ensure_ascii=False, default=str)
        if any(x in text for x in kw):
            drop.append(k)
    return drop


def main() -> int:
    apply = "--apply" in sys.argv
    org_id = 1
    if "--org" in sys.argv:
        org_id = int(sys.argv[sys.argv.index("--org") + 1])

    print("=" * 78)
    print("清理审计快照里的学生 PII（V-145）")
    print("=" * 78)

    kw, breakdown = _keywords(org_id)
    if not kw:
        print("!! 关键词集合为空 —— 名册与账号都没取到，**停止**（空集合会被误判成「无需清理」）")
        return 2
    print(f"关键词：{len(kw)} 个（" + " / ".join(f"{k} {v}" for k, v in breakdown.items()) + "）")

    total = AuditLog.objects.count()
    print(f"审计总行数：{total}")

    planned: list[tuple[int, str, list[str]]] = []
    report_only: list[tuple[int, str, str]] = []

    for row in AuditLog.objects.values("id", "action", "target_type", *SNAP_FIELDS,
                                       *REPORT_ONLY_FIELDS).iterator(chunk_size=500):
        is_student = row.get("target_type") in STUDENT_TARGET_TYPES
        for f in SNAP_FIELDS:
            snap = row.get(f)
            if not isinstance(snap, dict) or not snap:
                continue
            drop = _hit_keys(snap, kw, student_row=is_student)
            if drop:
                planned.append((row["id"], f, drop))
        for f in REPORT_ONLY_FIELDS:
            v = row.get(f)
            if not v:
                continue
            text = json.dumps(v, ensure_ascii=False, default=str)
            if any(x in text for x in kw):
                report_only.append((row["id"], f, row["action"]))

    hit_ids = {pid for pid, _, _ in planned}
    print(f"\n待清理：{len(hit_ids)} 行 / {len(planned)} 处快照")
    if hit_ids:
        # ★ 按 target_type 分布，用来和 A29 的实测画像对账：
        #   对不上说明口径漂了，别只顾着清。
        dist: dict[str, int] = {}
        for tt in AuditLog.objects.filter(pk__in=list(hit_ids)).values_list(
                "target_type", flat=True):
            dist[tt] = dist.get(tt, 0) + 1
        print("  按 target_type：" + " / ".join(
            f"{k} {v}" for k, v in sorted(dist.items(), key=lambda x: -x[1])))
    for pid, f, drop in planned[:20]:
        print(f"  id={pid:>7}  {f:<6} 删除键 {sorted(drop)}")
    if len(planned) > 20:
        print(f"  … 其余 {len(planned) - 20} 处省略")

    if report_only:
        print(f"\n★ 另有 {len(report_only)} 处命中在审计**元数据**字段里（不自动处理，需人工判断）：")
        for pid, f, action in report_only[:10]:
            print(f"  id={pid:>7}  {f:<10} action={action}")
        print("  这些字段属于「审计记录本身」，脚本不动它们；"
              "若是正常业务文本（如理由里写了人名），请评估是否需要改上游写法。")

    if not planned and not report_only:
        print("\n✅ 没有待清理项。")
        return 0

    if not apply:
        print("\n（dry-run）未写入。加 --apply 执行。")
        return 0

    changed = 0
    emptied = 0
    for pid, f, drop in planned:
        log = AuditLog.objects.filter(pk=pid).values(f).first()
        if not log:
            continue
        snap = log.get(f)
        if not isinstance(snap, dict):
            continue
        new = {k: v for k, v in snap.items() if k not in drop}
        if new == snap:            # 幂等：已被别的进程清过
            continue
        if not new:
            emptied += 1
        AuditLog.objects.filter(pk=pid).update(**{f: new or None})
        changed += 1

    print(f"\n✅ 已清理 {changed} 处快照（其中整段变空置 None {emptied} 处）")
    print("★ 请再跑一次 `verify_acceptance_resilience_perf_security.py` 确认 A29 转绿。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
