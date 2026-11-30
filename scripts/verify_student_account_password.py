# -*- coding: utf-8 -*-
"""学生账号密码升级专项验证（HTTP 级，事务内全量回滚）。

覆盖：班级码认人 → 首次设密 → 账号/学号登录 → 改密强制验旧 →
教师班级内个案重置 → 越权重置拒绝 → 班级码链路兼容。

★ 所有写操作都在 `transaction.atomic()` + `set_rollback(True)` 内，
  不改动开发库里演示学生的真实密码。
"""
from __future__ import annotations

import os
import sys
import uuid

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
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
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from django.core.cache import cache  # noqa: E402
from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.practice.tokens import issue_entry_code, verify_student_token  # noqa: E402

ORG_ID = 1
CLASSROOM_ID = 257
STUDENT_ID = 625
STUDENT_NO = "25251401"

PASSWD_A = "Student#Verify2026A"
PASSWD_B = "Student#Verify2026B"
PASSWD_C = "Student#Verify2026C"

# 连库self-check：打印**客户端配置的端口**（inet_server_port 报的是容器内端口，
# Docker 映射 15433→5432 时会误导），避免漏 ZF_DB_PORT 连到另一项目的同名库。
from django.conf import settings  # noqa: E402

_db = settings.DATABASES["default"]
print("DB =", f"{_db['HOST']}:{_db['PORT']}/{_db['NAME']}")

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"[OK] {name}")
    else:
        failed.append(name)
        print(f"[FAIL] {name} {detail}")


def data_of(resp):
    return (resp.data or {}).get("data") or {}


def code_of(resp):
    return (resp.data or {}).get("code") or ""


def main() -> None:
    cache.clear()
    with transaction.atomic():
        student = User._base_manager.get(pk=STUDENT_ID)
        student.set_unusable_password()
        student.save(update_fields=["password", "updated_at"])
        student.refresh_from_db()
        check("初始状态：演示学生无可用密码", not student.can_login)

        entry_code = issue_entry_code(org_id=ORG_ID, classroom_id=CLASSROOM_ID)

        anon = APIClient()
        # ── 1. 班级码认人（兼容旧链路）──
        r = anon.post("/api/v1/p/enter/", {
            "entry_code": entry_code,
            "student_no": STUDENT_NO,
            "name": "包致廷",
        }, format="json")
        check("班级码认人成功", r.status_code == 200 and code_of(r) == "OK",
              str(r.data))
        enter_token = data_of(r).get("token", "")
        check("认人返回首设密标记", data_of(r).get("has_password") is False,
              str(data_of(r)))
        check("认人返回账号", bool(data_of(r).get("username")), str(data_of(r)))

        # ── 2. 首次设密 ──
        r = anon.post("/api/v1/p/password/", {
            "new_password": PASSWD_A,
        }, format="json", HTTP_X_STUDENT_TOKEN=enter_token)
        check("首次设密成功", r.status_code == 200 and code_of(r) == "OK",
              str(r.data))
        account = data_of(r).get("username", "")
        check("设密返回完整账号", account.startswith("stu-1-"), str(data_of(r)))

        student.refresh_from_db()
        check("身份行获得可用密码", student.can_login)

        # ── 3. 账号密码登录 ──
        cache.clear()
        r = anon.post("/api/v1/p/login/", {
            "account": account,
            "password": PASSWD_A,
        }, format="json")
        check("完整账号登录成功", r.status_code == 200 and code_of(r) == "OK",
              str(r.data))
        login_token = data_of(r).get("token", "")
        ident = verify_student_token(login_token)
        check("登录令牌绑定同一身份行",
              int(ident["student_identity_id"]) == STUDENT_ID, str(ident))

        # ── 4. 学号 + 班级码登录 ──
        cache.clear()
        r = anon.post("/api/v1/p/login/", {
            "account": STUDENT_NO,
            "password": PASSWD_A,
            "entry_code": entry_code,
        }, format="json")
        check("学号+班级码登录成功", r.status_code == 200 and code_of(r) == "OK",
              str(r.data))

        # ── 5. 错误密码：统一失败码，不泄露账号存在 ──
        cache.clear()
        r = anon.post("/api/v1/p/login/", {
            "account": account,
            "password": "WrongPassword#2026",
        }, format="json")
        check("错误密码返回认证失败",
              r.status_code == 401 and code_of(r) == "AUTH.INVALID_CREDENTIALS",
              str(r.data))
        check("失败提示不区分账号是否存在", "密码" in str(r.data) and "不存在" not in str(r.data),
              str(r.data))

        # ── 6. 已设密后改密必须验旧 ──
        r = anon.post("/api/v1/p/password/", {
            "new_password": PASSWD_B,
        }, format="json", HTTP_X_STUDENT_TOKEN=login_token)
        check("改密缺原密码被拒绝",
              r.status_code == 401 and code_of(r) == "AUTH.INVALID_CREDENTIALS",
              str(r.data))
        r = anon.post("/api/v1/p/password/", {
            "old_password": PASSWD_A,
            "new_password": PASSWD_B,
        }, format="json", HTTP_X_STUDENT_TOKEN=login_token)
        check("带原密码改密成功", r.status_code == 200 and code_of(r) == "OK",
              str(r.data))

        cache.clear()
        r = anon.post("/api/v1/p/login/", {
            "account": account, "password": PASSWD_B,
        }, format="json")
        check("新密码可登录", r.status_code == 200 and code_of(r) == "OK", str(r.data))

        # ── 7. 登录令牌能访问我的练习 ──
        r = anon.get("/api/v1/p/mine/", HTTP_X_STUDENT_TOKEN=login_token)
        check("登录令牌可读我的练习", r.status_code == 200 and code_of(r) == "OK",
              str(r.data)[:300])

        # ── 8. 教师个案重置（本人可管理班级）──
        admin = User._base_manager.get(username="admin")
        teacher = APIClient()
        teacher.force_authenticate(user=admin)
        r = teacher.post(
            f"/api/v1/p/classes/{CLASSROOM_ID}/students/{STUDENT_ID}/reset-password/",
            {"new_password": PASSWD_C}, format="json")
        check("机构管理员可重置本班学生密码",
              r.status_code == 200 and code_of(r) == "OK", str(r.data))
        cache.clear()
        r = anon.post("/api/v1/p/login/", {
            "account": account, "password": PASSWD_C,
        }, format="json")
        check("重置后新密码可登录", r.status_code == 200 and code_of(r) == "OK",
              str(r.data))

        # ── 9. 非本班教师重置被拒 ──
        outsider = User._base_manager.create(
            username=f"verify-teacher-{uuid.uuid4().hex[:8]}",
            org_id=ORG_ID, role=Role.TEACHER, real_name="越权验证教师")
        outsider.set_password("Teacher#Verify2026")
        outsider.save(update_fields=["password", "updated_at"])
        client2 = APIClient()
        client2.force_authenticate(user=outsider)
        r = client2.post(
            f"/api/v1/p/classes/{CLASSROOM_ID}/students/{STUDENT_ID}/reset-password/",
            {"new_password": "Another#Verify2026"}, format="json")
        check("非本班教师重置被拒",
              r.status_code == 403 and code_of(r) == "AUTH.FORBIDDEN", str(r.data))

        # ── 10. 弱密码 / 短密码被拒 ──
        cache.clear()
        r = anon.post("/api/v1/p/password/", {
            "old_password": PASSWD_C, "new_password": "123",
        }, format="json", HTTP_X_STUDENT_TOKEN=login_token)
        check("弱密码被拒绝", r.status_code == 400, str(r.data))

        # ★ 放在最后：set_rollback 之后再查库会被 Django 判成 broken transaction。
        transaction.set_rollback(True)

    print(f"\n合计：{passed} 通过 / {len(failed)} 失败")
    if failed:
        print("失败项：", "、".join(failed))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
