"""学生端凭证：班级练习码与学生令牌。

★★ 两种凭证都是**无状态签名串**（`django.core.signing`），不落数据库：

    · 班级练习码  = sign({"k": "entry", "o": org_id, "c": classroom_id})
      教师端按班生成、发到班级群；验签得机构与班级。90 天有效，可重新签发轮换。

    · 学生令牌    = sign({"k": "stu", "o": org_id, "c": classroom_id,
                          "s": student_identity_id, "n": student_no})
      学生用班级码 + 学号 + 姓名认人后签发；用于「我的练习 / 我的结果」跨任务查询。
      12 小时有效，存 sessionStorage，关页即失效。

★ 为什么不落库：
  学生端是「无账号」设计，新建凭证表等于引入一套账号体系（要迁移、要清理、
  要处理吊销），与既有的 `session_token`（同样无状态、绑在名册行上）不一致。
  签名串验签即得全部上下文，撤销靠「重新签发轮换班级码 + TTL 到期」实现。

★ 安全边界：
  · 学生令牌**只用于列表与结果查询**，绝不用于取卷；取卷仍走 `/s/{token}` 绑定。
  · 令牌接口 `AllowAny` + 不接 JWT（与扫码链路物理隔离），但令牌本身带签名，
    篡改即验签失败。
  · 越权查询（学生甲拿令牌查学生乙的练习）由视图按令牌身份强制过滤，返回 404。
"""
from __future__ import annotations

from typing import Any

from django.core import signing

#: 班级练习码有效期（秒）：90 天
ENTRY_CODE_MAX_AGE = 90 * 24 * 3600
#: 学生令牌有效期（秒）：12 小时
STUDENT_TOKEN_MAX_AGE = 12 * 3600

_SALT_ENTRY = "practice.entry-code"
_SALT_STU = "practice.student-token"


class InvalidCredential(Exception):
    """签名无效或已过期。视图据此返回明确的认证失败。"""


def issue_entry_code(*, org_id: int, classroom_id: int) -> str:
    """签发班级练习码。"""
    return signing.dumps(
        {"k": "entry", "o": int(org_id), "c": int(classroom_id)},
        salt=_SALT_ENTRY,
    )


def verify_entry_code(code: str) -> dict[str, int]:
    """验签班级练习码，返回 ``{org_id, classroom_id}``。失败抛 InvalidCredential。"""
    try:
        data = signing.loads(
            str(code).strip(), salt=_SALT_ENTRY, max_age=ENTRY_CODE_MAX_AGE)
    except (signing.BadSignature, signing.SignatureExpired) as exc:
        raise InvalidCredential("班级练习码无效或已过期") from exc
    if data.get("k") != "entry":
        raise InvalidCredential("凭证类型不匹配")
    return {"org_id": int(data["o"]), "classroom_id": int(data["c"])}


def issue_student_token(
    *, org_id: int, classroom_id: int, student_identity_id: int,
    student_no: str,
) -> str:
    """签发学生令牌。"""
    return signing.dumps(
        {
            "k": "stu",
            "o": int(org_id),
            "c": int(classroom_id),
            "s": int(student_identity_id),
            "n": str(student_no),
        },
        salt=_SALT_STU,
    )


def verify_student_token(token: str) -> dict[str, Any]:
    """验签学生令牌。失败抛 InvalidCredential。"""
    try:
        data = signing.loads(
            str(token).strip(), salt=_SALT_STU, max_age=STUDENT_TOKEN_MAX_AGE)
    except (signing.BadSignature, signing.SignatureExpired) as exc:
        raise InvalidCredential("登录已失效，请重新认人") from exc
    if data.get("k") != "stu":
        raise InvalidCredential("凭证类型不匹配")
    return {
        "org_id": int(data["o"]),
        "classroom_id": int(data["c"]),
        "student_identity_id": int(data["s"]),
        "student_no": str(data["n"]),
    }
