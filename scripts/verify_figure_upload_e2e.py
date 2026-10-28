"""配图端到端：上传 → 建题带选项图 → 组卷门禁 → 逐图确认 → 进池。

═══════════════════════════════════════════════════════════════════════
为什么需要这个脚本（2026-10-27）
═══════════════════════════════════════════════════════════════════════

在此之前，`question_image` 表**长期 0 行**，「配图功能」从未真实跑通过一次。
链条上有五个断点，其中四个是「键名对不上 / 传了被丢弃」这类**不报错**的：

  1. `POST /media/assets/` **端点不存在** → 界面上无处传图
  2. `create_question()` **不读** `option["image_asset_id"]` → 传了静默丢弃、返 200
  3. 快照 `options[]` 没有 `image_asset_id` 键 → 卷面选项恒空白
  4. 三个读取方读 `snap["figures"]`，快照写的却是 `images` → 配图对外恒空数组
  5. 前端 submit 的 `options.map` 漏掉该键 → 同上

单测能锁住每一环，但**锁不住「串起来能不能用」**。本脚本走完整 HTTP 链路，
出口判据只有一句：

    四选项全图的题 → 上传 4 张 → 建题成功 → 库里 4 行 OPTION_A~D
    → 组卷池拦住 → 逐张确认 → 第 4 张确认后才进池

═══════════════════════════════════════════════════════════════════════
零残留
═══════════════════════════════════════════════════════════════════════

库里是真实数据（机构 1 有真实课程/题库/试卷）。所以：

  · 对象存储用 `MemoryStorage` —— 不往磁盘 `.zf-storage/` 写任何文件；
  · 整段包在 `transaction.atomic()` 里，跑完抛 `_ForcedRollback`
    → PostgreSQL 整体回滚，构造的题/图/asset **从未提交**。

★ 不使用「按前缀清理」：库里真实题干一旦巧合命中就是数据事故。
"""

from __future__ import annotations

import io
import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from django.db.models import QuerySet  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.knowledge.models import Course  # noqa: E402
from apps.media.models import Asset  # noqa: E402
from apps.media.storage import MemoryStorage, set_backend  # noqa: E402
from apps.org.models import Org  # noqa: E402
from apps.paper.services import PaperService  # noqa: E402
from apps.questionbank.figures import (  # noqa: E402
    option_image_map,
    resolve_option_images,
    snapshot_images,
)
from apps.questionbank.models import (  # noqa: E402
    Question,
    QuestionImage,
    QuestionOption,
)

PASS: list[str] = []
FAIL: list[str] = []

UPLOAD_URL = "/api/v1/media/assets/"
QUESTION_URL = "/api/v1/questions/"


class _ForcedRollback(Exception):
    """断言跑完后强制回滚，保证零残留。"""


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  {'[OK]  ' if ok else '[FAIL]'} {name}" + (f"  —— {detail}" if detail else ""))


def _png(seed: int) -> bytes:
    """造一张可区分的小 PNG（真魔数，能过 `validate_upload` 的魔数校验）。"""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (60 + seed * 10, 40 + seed * 5), (seed * 30, 60, 200)).save(
        buf, format="PNG"
    )
    return buf.getvalue()


def _pick_world() -> tuple[Org, User, Course]:
    """取机构 1 的学校账户与一门课程（真实数据，不新建）。"""
    org = Org.objects.filter(pk=1).first()
    if org is None:
        raise SystemExit("★ 库里没有机构 1 —— 本脚本要跑在真库上，先确认 ZF_DB_* 配置")

    user = (
        User.objects.filter(org_id=org.id, role=Role.ORG_ADMIN, is_active=True).first()
        or User.objects.filter(org_id=org.id, role=Role.TEACHER, is_active=True).first()
    )
    if user is None:
        raise SystemExit(f"★ 机构 {org.id} 没有可用的学校账户/教师账户")

    course = Course.objects.filter(org_id=org.id, deleted_at__isnull=True).first()
    if course is None:
        raise SystemExit(f"★ 机构 {org.id} 没有课程，无法建题")
    return org, user, course


def _upload(client: APIClient, seed: int):
    from django.core.files.uploadedfile import SimpleUploadedFile

    f = SimpleUploadedFile(f"opt-{seed}.png", _png(seed), content_type="image/png")
    return client.post(UPLOAD_URL, {"file": f}, format="multipart")


def _approve(client: APIClient, qid: int):
    """审核通过。★ 必须带 `action`：不带时后端报「该字段是必填项」，
    这个 400 看起来像被配图闸门拦住，其实**根本没走到门禁**。"""
    return client.post(
        f"/api/v1/questions/{qid}/approve/", {"action": "APPROVE"}, format="json"
    )


def _run(org: Org, user: User, course: Course) -> None:
    client = APIClient()
    client.force_authenticate(user=user)

    # ── 1 · 上传四张选项图 ──────────────────────────────
    print("\n【1】上传四张选项图 → asset_id")
    asset_ids: list[int] = []
    for seed in range(1, 5):
        resp = _upload(client, seed)
        check(
            f"第 {seed} 张上传返回 201",
            resp.status_code == 201,
            "" if resp.status_code == 201 else f"{resp.status_code} {resp.content[:200]}",
        )
        if resp.status_code != 201:
            return
        body = resp.json()["data"]
        asset_ids.append(body["id"])
        # ★ 宽高必须解析出来：`paper/export.py` 用 `a.width/a.height` 算排版比例
        check(
            f"第 {seed} 张返回像素宽高",
            bool(body.get("width")) and bool(body.get("height")),
            f"{body.get('width')}×{body.get('height')}",
        )

    # ── 2 · 建题：四个选项各带一张图，正文留空 ───────────
    print("\n【2】建题（四项全图、content_text 全空）")
    stem = "ZFVERIFY 下列四项三视图中正确的是________。"
    resp = client.post(
        QUESTION_URL,
        {
            "course_id": course.id,
            "question_type": "SINGLE_CHOICE",
            "stem_text": stem,
            "answer": {"value": "B"},
            "source_type": "MANUAL",
            "check_duplicate": False,
            "options": [
                {"label": lb, "content_text": "", "image_asset_id": aid}
                for lb, aid in zip("ABCD", asset_ids)
            ],
        },
        format="json",
    )
    check("建题返回 201", resp.status_code == 201,
          "" if resp.status_code == 201 else f"{resp.status_code} {resp.content[:300]}")
    if resp.status_code != 201:
        return
    qid = resp.json()["data"]["id"]
    print(f"        question_id={qid}")

    # ── 3 · 库里真的是 4 行 QuestionImage ────────────────
    print("\n【3】`question_image` 落库形态（这是整个 B2 的出口判据）")
    imgs = list(
        QuestionImage.objects.filter(question_id=qid, deleted_at__isnull=True).order_by(
            "attach_point"
        )
    )
    check("四选项全图 → 4 行 QuestionImage", len(imgs) == 4, f"{len(imgs)} 行")
    check(
        "挂载点是 OPTION_A~D",
        [i.attach_point for i in imgs] == ["OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"],
        str([i.attach_point for i in imgs]),
    )
    check(
        "新图全部 PENDING（逐图确认的起点）",
        all(i.review_status == "PENDING" for i in imgs),
        str(sorted({i.review_status for i in imgs})),
    )
    # ★ 不得写 `QuestionOption.image_asset`：那是要废弃的字段，
    #   走它等于绕过组卷门禁（门禁只查 QuestionImage）
    check(
        "未写 QuestionOption.image_asset（避免两处事实源）",
        not QuestionOption.objects.filter(
            question_id=qid, image_asset__isnull=False
        ).exists(),
    )
    q = Question.objects.get(pk=qid)
    check("has_figure/figure_count 已同步", q.has_figure and q.figure_count == 4,
          f"has_figure={q.has_figure} count={q.figure_count}")

    # ── 4 · 审核：被配图闸门拦住 ─────────────────────────
    #
    # ★★ 这里原本写的是「直接查组卷池，断言它不在池里」—— 那是**假绿**：
    #   新建的题默认 `DRAFT`，`usable_for_paper()` 第一个条件就是
    #   `status=APPROVED`，所以不管配图什么状态它都不在池里。
    #   断言通过了，却一个配图判据都没验到。
    #
    #   正确的链路是先审核（这一步本身就撞配图闸门），再谈组卷池。
    print("\n【4】审核闸门（A31：有未确认配图不许审核通过）")
    r = _approve(client, qid)
    check(
        "四张图未确认 → 审核被拒",
        r.status_code >= 400,
        f"{r.status_code} {r.content[:160]}",
    )
    try:
        code = r.json().get("code")
    except Exception:  # noqa: BLE001
        code = None
    check("拒绝码是 FIGURE.PENDING_CONFIRM（能引导「去确认配图」）",
          code == "FIGURE.PENDING_CONFIRM", str(code))

    # ── 5 · 逐张确认，最后一张才放行 ─────────────────────
    print("\n【5】逐图确认 → 第 4 张后才可审核、才进池")
    for i, img in enumerate(imgs, 1):
        r = client.post(
            f"/api/v1/questions/figures/{img.id}/confirm/",
            {"action": "CONFIRM"},
            format="json",
        )
        check(f"第 {i} 张确认接口 200", r.status_code == 200,
              "" if r.status_code == 200 else f"{r.status_code} {r.content[:200]}")
        if i < 4:
            still = _approve(client, qid)
            check(f"确认 {i}/4 张后审核仍被拦（说明没有只看第一张）",
                  still.status_code >= 400, str(still.status_code))

    r = _approve(client, qid)
    check("四张全部确认后审核通过", r.status_code < 300,
          f"{r.status_code} {r.content[:200]}")

    pool = Question.objects.for_org(org.id).usable_for_paper()
    check("审核通过后进组卷池", pool.filter(pk=qid).exists())
    q.refresh_from_db()
    check("单题属性与池判据一致（已确认 + 已审核）", q.is_usable_for_paper is True)

    # ── 6 · 读取侧：快照 → 卷面/答题页能拿到选项图 ───────
    print("\n【6】读取侧（B1：快照键名 + 选项图解析）")
    snap = PaperService._build_snapshot(Question.objects.get(pk=qid))
    images = snapshot_images(snap)
    check("快照带 4 张图", len(images) == 4, f"{len(images)} 张")
    check("快照里不出现 `figures` 键", "figures" not in snap)
    resolved = resolve_option_images(snap.get("options"), images)
    by_label = {o.get("label"): o.get("image_asset_id") for o in resolved}
    check(
        "四个选项各自解析出自己的 asset_id（卷面不再空白）",
        [by_label.get(lb) for lb in "ABCD"] == asset_ids,
        str(by_label),
    )
    check(
        "option_image_map 覆盖 A~D",
        set(option_image_map(images)) == {"OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"},
    )

    # ── 7 · 引用计数：配图被题引用过 ─────────────────────
    print("\n【7】Asset.ref_count（否则已发布试卷的图能被删成死链）")
    for aid in asset_ids:
        check(
            f"asset {aid} ref_count ≥ 1",
            (Asset.objects.get(pk=aid).ref_count or 0) >= 1,
            str(Asset.objects.get(pk=aid).ref_count),
        )


def main() -> int:
    print("=" * 72)
    print("配图端到端：上传 → 建题 → 门禁 → 确认 → 进池")
    print("=" * 72)

    before = {
        "question": Question.objects.count(),
        "question_image": QuestionImage.objects.count(),
        "asset": Asset.objects.count(),
    }
    print(f"基线：{before}")

    set_backend(MemoryStorage())
    org, user, course = _pick_world()
    print(f"账号：{user.username}（{user.role}，org={org.id}）｜课程：{course.name}")

    try:
        with transaction.atomic():
            _run(org, user, course)
            raise _ForcedRollback
    except _ForcedRollback:
        print("\n（事务已回滚：构造数据未提交，零残留）")
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        FAIL.append(f"脚本异常：{exc}")
        print(f"\n[FAIL] 脚本异常：{exc}")
        import traceback

        traceback.print_exc()
    finally:
        set_backend(None)

    # ── 对账 ──
    after = {
        "question": Question.objects.count(),
        "question_image": QuestionImage.objects.count(),
        "asset": Asset.objects.count(),
    }
    print("\n" + "=" * 72)
    check("回滚后计数回到基线（零残留）", after == before,
          f"before={before} after={after}")
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    print("=" * 72)
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print(f"  ✗ {f}")
        return 1
    print("  ✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
