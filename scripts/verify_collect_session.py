"""手机扫码采集的专项验证（2026-11-21）。

覆盖 K1–K9：
  K1  签发令牌能解出正确作用域（org / assignment / batch / operator）
  K2  篡改一个字节 → 拒绝
  K3  过期 → 拒绝（`max_age` 到期的路径）
  K4  名册**只**返回 student_id / student_no / name（没有分数键）
  K5  批次不属于该作业 → 签发时就拒绝
  K6  跨批次查卡 → 404（令牌不能读别的批次的卡）
  K7  同一张图传两次 → 第二次 duplicate=true，且**不新建卡**
  K8  指派一名不在本作业名册里的学生 → 拒绝
  K9  空图 / 非图片格式 → 拒绝
  K10 进场自检返回作业名/批次/卡片数，且**不含任何分数或学生隐私字段**
  K11 自检里的长宽比 = **角标四边形**的比例（手机端倾斜校验的唯一依据）
  K12 手机端显示的姓名/学号与 PC 名册完全一致（对判据 5 的机械化验证）

★★ 写库部分全在 `transaction.atomic()` 里回滚。
   ★ 上传会往对象存储写一个真实文件（存储不支持回滚），
     用 400×600 的白图，几 KB，可接受。
"""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection, transaction  # noqa: E402

print("DB =", settings.DATABASES["default"]["HOST"],
      ":", settings.DATABASES["default"]["PORT"],
      "/", settings.DATABASES["default"]["NAME"])
with connection.cursor() as cur:
    cur.execute("select current_database()")
    print("server says:", cur.fetchone()[0])

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  [ok] {name}")
    else:
        failed.append(name)
        print(f"  [FAIL] {name} {detail}")


ORG = 1
BATCH = 213
OTHER_BATCH = 214


def _png() -> bytes:
    """400×600 白图：足够过图片校验，又只有几 KB。"""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (400, 600), "white").save(buf, format="PNG")
    return buf.getvalue()


def main() -> int:
    from apps.common.exceptions import ValidationFailed, ZfError
    from apps.common.signing import TokenError, loads
    from apps.omr import collect
    from apps.omr.models import ScanBatch, ScanCard

    b = ScanBatch.objects.for_org(ORG).filter(pk=BATCH).first()
    if b is None:
        print(f"批次 {BATCH} 不存在，无法验证")
        return 1
    asg = int(b.assignment_id)

    print("\n== K1 令牌作用域 ==")
    s = collect.issue(org_id=ORG, assignment_id=asg, batch_id=BATCH,
                      operator_id=1)
    sc = collect.scope_from_token(s["token"])
    check("K1 作用域四要素一致",
          (sc.org_id, sc.assignment_id, sc.batch_id) == (ORG, asg, BATCH),
          f"got {sc}")

    print("\n== K2 篡改 ==")
    bad = s["token"][:-4] + ("aaaa" if not s["token"].endswith("aaaa") else "bbbb")
    try:
        collect.scope_from_token(bad)
        check("K2 篡改被拒", False, "竟然通过了")
    except ZfError:
        check("K2 篡改被拒", True)

    print("\n== K3 过期 ==")
    try:
        loads(s["token"], max_age=-1)
        check("K3 过期被拒", False, "竟然通过了")
    except TokenError:
        check("K3 过期被拒", True)

    print("\n== K4 名册字段 ==")
    r = collect.roster(sc)
    keys = set(r["items"][0].keys()) if r["items"] else set()
    check("K4 只含 student_id / student_no / name",
          keys == {"student_id", "student_no", "name"}, f"keys={keys}")
    check("K4 不含分数类字段",
          not any("score" in k or "grade" in k for k in keys), f"keys={keys}")

    print("\n== K10 进场自检 ==")
    info = collect.session_info(sc)
    check("K10 批次/作业号一致",
          (info["batch_id"], info["assignment_id"]) == (BATCH, asg),
          f"got {info}")
    check("K10 有作业标题", bool(info["assignment_title"]),
          f"title={info['assignment_title']!r}")
    real_cards = (ScanCard.objects.for_org(ORG)
                  .filter(scan_batch_id=BATCH).exclude(status="VOID").count())
    check("K10 卡片数与库里一致", info["cards_in_batch"] == real_cards,
          f"info={info['cards_in_batch']} db={real_cards}")

    # ★ 令牌泄漏时最怕的是「顺手把分数也带出去」：这里对**所有键名**扫一遍
    flat = " ".join(str(k).lower() for k in info.keys())
    check("K10 没有分数/隐私字段",
          not any(t in flat for t in ("score", "grade", "mark", "phone",
                                      "id_card", "email")), f"keys={list(info)}")

    print("\n== K11 长宽比 ==")
    from apps.omr.collect import PAGE_MM

    style = getattr(b.sheet_template, "style", None) if b.sheet_template_id else None
    if style is None:
        check("K11 无页面设置时返回 None（跳过倾斜校验）", info["aspect"] is None,
              f"aspect={info['aspect']}")
    else:
        w, h = PAGE_MM[str(style.page_size).upper()]
        if str(style.orientation).upper() == "LANDSCAPE":
            w, h = h, w
        # ★ 口径是**四角围成的四边形**，不是纸张：角点比纸边各内缩一个页边距
        margin = float(style.margin_mm or 0)
        expected = (w - 2 * margin) / (h - 2 * margin)
        check("K11 长宽比 = 角标四边形（不是纸张）",
              info["aspect"] is not None
              and abs(float(info["aspect"]) - expected) < 0.005,
              f"aspect={info['aspect']} expected={round(expected, 4)}"
              f" 纸张比={round(w / h, 4)} margin={margin}")

    print("\n== K5 批次与作业不符 ==")
    try:
        collect.issue(org_id=ORG, assignment_id=asg + 99999,
                      batch_id=BATCH, operator_id=1)
        check("K5 错配被拒", False, "竟然通过了")
    except ValidationFailed:
        check("K5 错配被拒", True)

    with transaction.atomic():
        cards_before = ScanCard.objects.for_org(ORG).filter(
            scan_batch_id=BATCH).count()

        print("\n== K7 同图去重 ==")
        data = _png()
        r1 = collect.upload_card(sc, filename="a.png", data=data,
                                 mime="image/png")
        r2 = collect.upload_card(sc, filename="a.png", data=data,
                                 mime="image/png")
        cards_after = ScanCard.objects.for_org(ORG).filter(
            scan_batch_id=BATCH).count()
        check("K7 第一次建卡", r1.get("duplicate") is False, f"{r1}")
        check("K7 第二次判为重复", r2.get("duplicate") is True, f"{r2}")
        check("K7 重复上传不新增卡",
              cards_after == cards_before + 1,
              f"before={cards_before} after={cards_after}")
        check("K7 两次返回同一张卡", r1["card_id"] == r2["card_id"],
              f"{r1['card_id']} vs {r2['card_id']}")

        print("\n== K12 手机端姓名与名册一致 ==")
        # ★ 「判据 5：抽 5 张核对姓名学号」的机械化版本。
        #   它专门盯 `getattr(user, "name")` 这类恒空的写法：`User` 的姓名字段
        #   叫 `real_name`，字段名一旦写错，姓名恒为 ''，而接口照样 200、
        #   页面照样不报错——指派成功了老师却只看到学号。
        items = collect.roster(sc)["items"]
        sample = items[:5]
        bad = []
        for it in sample:
            collect.assign_student(sc, card_id=r1["card_id"],
                                   student_id=it["student_id"])
            st = collect.card_status(sc, r1["card_id"])
            if st["student_name"] != it["name"] or st["student_no"] != it["student_no"]:
                bad.append((it["student_no"], "名册", it["name"],
                            "手机端", st["student_name"]))
        check("K12 指派后手机端姓名学号与名册一致（抽 5 人）", not bad, f"{bad}")
        check("K12 姓名不是空串", all(it["name"] for it in sample),
              f"样例={[it['name'] for it in sample]}")

        print("\n== K6 跨批次查卡 ==")
        other = (ScanBatch.objects.for_org(ORG)
                 .exclude(pk=BATCH).order_by("id").first())
        if other is not None:
            sc2 = collect.CollectScope(
                org_id=ORG, assignment_id=asg,
                batch_id=other.id, operator_id=1)
            try:
                collect.card_status(sc2, r1["card_id"])
                check("K6 跨批次读卡被拒", False, "竟然读到了")
            except ZfError:
                check("K6 跨批次读卡被拒", True)
        else:
            print("  [skip] 没有第二个批次")

        print("\n== K8 指派不在名册的学生 ==")
        try:
            collect.assign_student(sc, card_id=r1["card_id"],
                                   student_id=99999999)
            check("K8 非名册学生被拒", False, "竟然通过了")
        except ValidationFailed:
            check("K8 非名册学生被拒", True)

        print("\n== K9 内容校验 ==")
        try:
            collect.upload_card(sc, filename="e.png", data=b"",
                                mime="image/png")
            check("K9 空图被拒", False, "竟然通过了")
        except ValidationFailed:
            check("K9 空图被拒", True)
        try:
            collect.upload_card(sc, filename="e.pdf", data=b"%PDF-1.4",
                                mime="application/pdf")
            check("K9 非图片被拒", False, "竟然通过了")
        except ValidationFailed:
            check("K9 非图片被拒", True)

        transaction.set_rollback(True)

    print(f"\n{'=' * 46}")
    print(f"PASS {passed}  FAIL {len(failed)}")
    if failed:
        for f in failed:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
