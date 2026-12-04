"""图库「按人筛选」回归（2026-12-04）。

★★ 本脚本钉的四件事

  **一、`owner_id` 只收窄、不覆盖**
    与关键词/图形类型同时给时，两者**都**生效。图库筛选条是「与」关系，
    任何一个条件被后面的条件顶掉，老师看到的就是「明明筛了 A 冒出 B」。

  **二、`owner_id=0` 是「未标注归属」**
    迁移前上传的图 `created_by` 为空，它们必须有自己的入口。
    丢掉这一组，各人的张数之和就永远小于「全部」，而那个差额没人会去查。

  **三、下拉计数与列表同源**
    `creators` 里每个人的张数，必须等于 `?owner_id=<他>` 的 `total`；
    全部人的张数之和必须等于不带 `owner_id` 的 `total`。两处各数一遍
    迟早漂移，而漂移只表现为「数字对不上」，没人会报这个 bug。

  **四、非法参数 400**
    `owner_id=abc` 静默忽略会返回「全部人的图」，前端以为筛过了。

★ 数据自建自清（`MARK` 前缀 + 记 id），可反复跑；不碰既有行。
★ 允许 sqlite（本脚本只验过滤语义，不依赖 PG 特性）；默认走 PG。

运行::

    python scripts/verify_figure_owner_filter.py
    ZF_DB_ENGINE=sqlite python scripts/verify_figure_owner_filter.py
"""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
if os.environ.get("ZF_DB_ENGINE") != "sqlite":
    # ★ 必须显式给 PORT：settings 默认 5432 是别的项目的库，
    #   漏了会连错库并报「密码错误」（误导性极强）。
    os.environ["ZF_DB_HOST"] = "127.0.0.1"
    os.environ["ZF_DB_PORT"] = "15433"
    os.environ["ZF_DB_NAME"] = "zhifou"
    os.environ["ZF_DB_USER"] = "zhifou"
    os.environ["ZF_DB_PASSWORD"] = "zhifou"
    os.environ.pop("ZF_DB_ENGINE", None)

try:                                   # 控制台是 GBK
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.db import connection  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.figure.models import (  # noqa: E402
    FigureAsset,
    FigureFamily,
    FigureType,
    LifecycleStatus,
    ViewKind,
)
from apps.knowledge.models import Course  # noqa: E402
from apps.media.models import Asset, AssetKind  # noqa: E402
from apps.org.models import Org, OrgType  # noqa: E402

from rest_framework.test import APIClient  # noqa: E402

ASSETS = "/api/v1/figures/assets"
CREATORS = "/api/v1/figures/creators"
FAMILIES = "/api/v1/figures/families"
STAMP = time.strftime("%m%d%H%M%S")
MARK = f"VFO{STAMP}"

PASS = 0
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name}  {detail}")


def _data(resp) -> dict:
    body = resp.json()
    return body.get("data") or {}


def _ids(resp) -> list[int]:
    return [x["id"] for x in (_data(resp).get("items") or [])]


def main() -> int:
    with connection.cursor() as cur:
        cur.execute("select current_database()") if connection.vendor == "postgresql" else None
    print(f"DB: {connection.vendor} / {connection.settings_dict.get('NAME')}")
    if connection.vendor == "postgresql":
        with connection.cursor() as cur:
            cur.execute("select current_database()")
            print("库名:", cur.fetchone()[0])

    # ── 造数 ──
    org = Org.objects.create(name=f"{MARK}学校", type=OrgType.SCHOOL)

    def _teacher(tag: str, name: str) -> User:
        return User.objects.create_user(
            username=f"{MARK.lower()}_{tag}", password="Zf@123456",
            role=Role.TEACHER, org=org, real_name=name,
        )

    t_a = _teacher("a", "甲老师")
    t_b = _teacher("b", "乙老师")

    course = Course.objects.create(
        org=org, name=f"{MARK}机械基础", code=f"{MARK}-C1",
        created_by=t_a,
    )

    def _figure(title: str, owner: User | None, status: str = LifecycleStatus.ACTIVE) -> FigureAsset:
        asset = Asset.objects.create(
            org=org, kind=AssetKind.QUESTION_FIGURE,
            oss_key=f"{MARK}/{title}.png", mime="image/png", byte_size=1024,
            width=400, height=300,
        )
        return FigureAsset.objects.create(
            org=org, course=course, file=asset, title=f"{MARK}{title}",
            figure_type=FigureType.PART, view_kind=ViewKind.FRONT,
            status=status, created_by=owner,
        )

    a1 = _figure("甲-1", t_a)
    a2 = _figure("甲-2", t_a)
    b1 = _figure("乙-1", t_b)
    orphan = _figure("无主-1", None)
    draft = _figure("甲-草稿", t_a, status=LifecycleStatus.DRAFT)

    client = APIClient()
    client.force_authenticate(user=t_a)

    try:
        # ── F1 默认全校 ──
        r = client.get(f"{ASSETS}/", {"course_id": course.id, "page_size": 100})
        ids = set(_ids(r))
        check(
            "F1 默认「全部人」：本校两人的图都在，草稿不进列表",
            {a1.id, a2.id, b1.id, orphan.id} <= ids and draft.id not in ids,
            f"ids={sorted(ids)}",
        )
        total_all = _data(r).get("total")

        # ── F2 按人收窄 ──
        r = client.get(f"{ASSETS}/", {"course_id": course.id, "owner_id": t_a.id, "page_size": 100})
        ids = set(_ids(r))
        check(
            "F2 owner_id=甲 → 只有甲的图",
            ids == {a1.id, a2.id}, f"ids={sorted(ids)}",
        )

        r = client.get(f"{ASSETS}/", {"course_id": course.id, "owner_id": t_b.id, "page_size": 100})
        ids = set(_ids(r))
        check(
            "F3 owner_id=乙 → 只有乙的图",
            ids == {b1.id}, f"ids={sorted(ids)}",
        )

        # ── F4 下发创建人名字 ──
        row = next(x for x in _data(
            client.get(f"{ASSETS}/", {"course_id": course.id, "owner_id": t_b.id})
        )["items"] if x["id"] == b1.id)
        check(
            "F4 序列化器下发 created_by_id / created_by_name",
            row.get("created_by_id") == t_b.id and row.get("created_by_name") == "乙老师",
            f"got={row.get('created_by_id')}/{row.get('created_by_name')!r}",
        )
        check(
            "F5 别人的图 can_edit=false（写权限仍只认创建者）",
            row.get("can_edit") is False,
            f"can_edit={row.get('can_edit')!r}",
        )

        # ── F6 owner_id=0 未标注归属 ──
        r = client.get(f"{ASSETS}/", {"course_id": course.id, "owner_id": 0, "page_size": 100})
        ids = set(_ids(r))
        check(
            "F6 owner_id=0 → 未标注归属的历史图",
            ids == {orphan.id}, f"ids={sorted(ids)}",
        )

        # ── F7 与其它条件「与」关系 ──
        r = client.get(f"{ASSETS}/", {
            "course_id": course.id, "owner_id": t_a.id, "q": "甲-2", "page_size": 100,
        })
        ids = set(_ids(r))
        check(
            "F7 owner_id 与关键词同时生效（不是覆盖）",
            ids == {a2.id}, f"ids={sorted(ids)}",
        )
        r = client.get(f"{ASSETS}/", {
            "course_id": course.id, "owner_id": t_b.id, "q": "甲-2", "page_size": 100,
        })
        check("F8 条件矛盾时返回空，而不是退回全部", _ids(r) == [], f"ids={_ids(r)}")

        # ── F9 计数与列表同源 ──
        r = client.get(f"{CREATORS}/", {"course_id": course.id})
        items = _data(r)["items"]
        by_id = {x["id"]: x for x in items}
        check(
            "F9 下拉只含有图的人（草稿不算），乙的张数=1",
            by_id.get(t_b.id, {}).get("count") == 1,
            f"items={items}",
        )
        check(
            "F10 下拉张数之和 = 列表 total（同源，不各数一遍）",
            sum(x["count"] for x in items) == total_all,
            f"sum={sum(x['count'] for x in items)} total={total_all}",
        )

        # 每个人的 count 必须等于按人筛的 total —— 逐人核，不只看合计
        mismatch = []
        for it in items:
            got = _data(client.get(f"{ASSETS}/", {
                "course_id": course.id, "owner_id": it["id"], "page_size": 100,
            })).get("total")
            if got != it["count"]:
                mismatch.append((it["id"], it["count"], got))
        check(
            "F11 逐人：下拉张数 == 按人筛的 total",
            not mismatch, f"mismatch={mismatch}",
        )

        check(
            "F12 is_me 只对当前用户为真",
            by_id.get(t_a.id, {}).get("is_me") is True
            and by_id.get(t_b.id, {}).get("is_me") is False,
            f"a={by_id.get(t_a.id)}, b={by_id.get(t_b.id)}",
        )

        # ── F13 all=1 时列表与计数一起放开草稿 ──
        r_all = client.get(f"{CREATORS}/", {"course_id": course.id, "all": 1})
        cnt_all = {x["id"]: x["count"] for x in _data(r_all)["items"]}
        r_all_list = client.get(f"{ASSETS}/", {
            "course_id": course.id, "all": 1, "page_size": 100,
        })
        check(
            "F13 all=1：计数与列表同步含草稿",
            cnt_all.get(t_a.id) == 3 and _data(r_all_list).get("total") == total_all + 1,
            f"a_count={cnt_all.get(t_a.id)} total={_data(r_all_list).get('total')}",
        )

        # ── F14 非法参数 ──
        r = client.get(f"{ASSETS}/", {"course_id": course.id, "owner_id": "abc"})
        check("F14 owner_id=abc → 400（不静默忽略）", r.status_code == 400, f"status={r.status_code}")

        # ── F15 别人的图能看不能改（回归 5 批的「只读」口径） ──
        r = client.patch(f"{ASSETS}/{b1.id}/", {"title": "改别人的图"}, format="json")
        check(
            "F15 PATCH 别人的图 → 403（列表能看≠能改）",
            r.status_code == 403, f"status={r.status_code}",
        )
        # ★ 对照组：自己的图必须能改。只验 403 会把「一律拒绝」当成通过。
        r = client.patch(f"{ASSETS}/{a1.id}/", {"title": f"{MARK}甲-1改"}, format="json")
        check("F16 PATCH 自己的图 → 200（不是一律 403）", r.status_code == 200, f"status={r.status_code}")

        # ── F17 新建族必须落归属 ──
        r = client.post(f"{FAMILIES}/", {
            "course_id": course.id, "name": f"{MARK}族甲",
            "view_kind": ViewKind.FRONT, "subject_shape": "简单支架",
        }, format="json")
        check("F17 新建图族 → 201", r.status_code == 201, f"status={r.status_code}")
        fam_a_id = _data(r).get("id")
        fam_a = FigureFamily.objects.filter(pk=fam_a_id).first()
        check(
            "F18 新建族的 created_by 落库（否则下次编辑自己建的族会 403）",
            fam_a is not None and fam_a.created_by_id == t_a.id,
            f"created_by={getattr(fam_a, 'created_by_id', None)}",
        )

        # ── F19 别人的族不能改 ──
        fam_b = FigureFamily.objects.create(
            org=org, course=course, name=f"{MARK}族乙",
            view_kind=ViewKind.FRONT, subject_shape="简单支架",
            created_by=t_b,
        )
        r = client.patch(f"{FAMILIES}/{fam_b.id}/", {"name": "改别人的族"}, format="json")
        check("F19 PATCH 别人的图族 → 403", r.status_code == 403, f"status={r.status_code}")

        # ── F20 不能把别人的图塞进自己的族（那是在改别人的资产） ──
        r = client.post(f"{FAMILIES}/{fam_a_id}/members/", {
            "asset_id": b1.id, "role": "DISTRACTOR",
        }, format="json")
        check("F20 往自己族里加别人的图 → 403", r.status_code == 403, f"status={r.status_code}")
    finally:
        # ── 清理：按记下的机构 id 删，不按名字批量删 ──
        # ★ 必须 `_raw_delete`（物理删）：这几张表都是软删模型，
        #   `.delete()` 只打 `deleted_at`、行还在，随后删 User 会被
        #   `Course.created_by` 的 PROTECT 拦住（实测报 ProtectedError）。
        #   顺序照外键依赖：图 → 资产 → 族 → 课 → 人 → 机构。
        org_id = org.id
        FigureAsset.objects.filter(org_id=org_id)._raw_delete(connection.alias)
        FigureFamily.objects.filter(org_id=org_id)._raw_delete(connection.alias)
        Asset.objects.filter(org_id=org_id)._raw_delete(connection.alias)
        Course.objects.filter(org_id=org_id)._raw_delete(connection.alias)
        User.objects.filter(org_id=org_id).delete()
        Org.objects.filter(id=org_id).delete()

    print(f"\n通过 {PASS} 项，失败 {len(FAIL)} 项")
    if FAIL:
        for f in FAIL:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
