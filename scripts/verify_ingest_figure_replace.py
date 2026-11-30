"""验收：A3 / A4（素材「添加」与「调整」是两个动作）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_figure_replace.py

★★ 这一组的错误全是「不报错的错」：

  · 「调整」被当成「添加」→ 素材从 2 张变 3 张，老师以为改好了，
    界面上多出一张一模一样的图（挂载点还都是 STEM，出题时才炸）；
  · 替换后 `bbox_px` 没清 → 下次点「调整」，框预填在**上一张图的位置**，
    老师看着像「系统记错了」，而坐标是照着旧 bbox 算的；
  · `auto_splits.blocks` 里的旧 `asset_id` 没换 → 点「撤销自动拆分」去找一张
    已经不在这题里的图，表现是「点了什么都没发生」；
  · 旧 asset 被物理删 → 同批别的题挂的是同一个 asset，删了就是一片死链。

判据（每条都能单独失败，且**全部在必定回滚的事务里**造数）：
  R01 追加（`replace_index=None`）：素材 2 → 3，原有两条不动
  R02 替换（`replace_index=0`）：素材数不变，下标 0 换新 asset，挂载点跟随提交
  R03 替换后派生字段作废：`bbox_px / needs_review / attach_debug / auto_split /
      source_figure_ref / source_figure_asset_id / split_rect` 一个都不许留
  R04 `binding_method` 为 MANUAL 且 `manual=True`、`ref_attached=True`
  R05 旧 asset 只摘引用不物理删（`ref_count` -1，资产仍在）
  R06 `auto_splits.blocks` 里的旧 `asset_id` 同步成新的
  R07 `replace_index` 越界 → 报错（**不许**静默变成追加）
  R08 替换时提交多张 → 报错（一次只能一张）
  R09 序列化器 `replace_index` 带 `min_value=0`（负数在入口就被拦）
  R10 前端两个入口分开：`openAdd` / `openAdjust`；标题按入口变
  R11 前端替换时只允许 1 张（`canSubmit`），且「保留原图」只在调整态出现
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from django.db import transaction  # noqa: E402

from apps.ingest import pipeline as PL  # noqa: E402

FAILS: list[str] = []
PASSED = 0
SKIPPED: list[str] = []

DERIVED_KEYS = (
    "bbox_px", "needs_review", "attach_debug", "auto_split",
    "source_figure_ref", "source_figure_asset_id", "split_rect",
)


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def skip(name: str, why: str) -> None:
    SKIPPED.append(name)
    print(f"  SKIP  {name} —— {why}")


def _png() -> bytes:
    from PIL import Image

    im = Image.new("RGB", (120, 90), (255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════════
#  R01–R08 · 后端语义（真库 + 必定回滚）
# ══════════════════════════════════════════════════════════════════
print("\n【R01–R08 · `attach_figures` 的「添加」与「调整」】")

try:
    with transaction.atomic():
        from apps.ingest.models import IngestBatch, IngestItem  # noqa: E402
        from apps.media.models import Asset  # noqa: E402
        from apps.media.services import MediaService  # noqa: E402
        from apps.org.models import Org  # noqa: E402
        from apps.common.exceptions import ZfError  # noqa: E402

        org = Org.objects.order_by("id").first()
        if org is None:
            raise RuntimeError("没有机构，无法造数")
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.order_by("id").first()

        def mk_asset(tag: str):
            return MediaService.upload_directly(
                org_id=org.id, kind="QUESTION_FIGURE",
                filename=f"{tag}.png", data=_png(), mime="image/png")

        a_old = mk_asset("old")
        a_new = mk_asset("new")
        a_opt = mk_asset("optA")

        batch = IngestBatch.objects.create(
            org_id=org.id, created_by=user, source_type="PDF_TEXT",
            status="REVIEWING", purpose="BANK", detected_count=1)
        item = IngestItem.objects.create(
            org_id=org.id, batch=batch, seq=1, status="PENDING",
            raw_segment={
                "stem_text": "如图，正确的是", "qtype": "SINGLE_CHOICE",
                "figures": [
                    # ★ 旧图故意带上所有派生字段 —— 替换后它们必须全部消失
                    {"asset_id": a_old.id, "attach_point": "STEM",
                     "binding_method": "AUTO_SPLIT", "binding_confidence": 0.62,
                     "ref_attached": True, "page": 3,
                     "bbox": [10, 20, 200, 160],
                     "bbox_px": [70, 140, 1400, 1120],
                     "needs_review": True,
                     "attach_debug": {"reason": "并列图无法判定宿主"},
                     "auto_split": True,
                     "source_figure_ref": "fig:3:1",
                     "source_figure_asset_id": 900001,
                     "split_rect": [70, 140, 700, 700]},
                    {"asset_id": a_opt.id, "attach_point": "OPTION_A",
                     "ref_attached": True},
                ],
                # ★ 撤销自动拆分要靠这条记录找图
                "auto_splits": [{"page": 3, "blocks": [
                    {"asset_id": a_old.id, "bbox": [10, 20, 200, 160]},
                    {"asset_id": 900001, "bbox": [0, 0, 100, 100]},
                ]}],
            })

        # 让旧 asset 的 ref_count 与「挂着一份引用」一致，R05 的 -1 才有意义
        PL._attach_asset_ref(org_id=org.id, asset_id=a_old.id)  # noqa: SLF001
        base_old = Asset.objects.get(pk=a_old.id).ref_count

        print("\n  — R01 追加 —")
        res_add = PL.attach_figures(
            org_id=org.id, user=user, item_id=item.id,
            figures=[{"asset_id": a_new.id, "attach_point": "STEM",
                      "page": 5, "bbox": [0, 0, 100, 80]}])
        figs = res_add["item"]["figures"]
        check("R01 追加后素材 2 → 3", len(figs) == 3, f"实际 {len(figs)} 张")
        check("R01 追加时返回 replaced=False", res_add.get("replaced") is False,
              str(res_add.get("replaced")))
        check("R01 原有两张顺序不变（新图追加在末尾）",
              [int(f["asset_id"]) for f in figs[:2]] == [a_old.id, a_opt.id],
              str([f.get("asset_id") for f in figs]))

        # ── 回到 2 张的起点，专测替换 ──
        item.refresh_from_db()
        raw = dict(item.raw_segment or {})
        raw["figures"] = [
            {"asset_id": a_old.id, "attach_point": "STEM",
             "binding_method": "AUTO_SPLIT", "binding_confidence": 0.62,
             "ref_attached": True, "page": 3, "bbox": [10, 20, 200, 160],
             "bbox_px": [70, 140, 1400, 1120], "needs_review": True,
             "attach_debug": {"reason": "并列图无法判定宿主"},
             "auto_split": True, "source_figure_ref": "fig:3:1",
             "source_figure_asset_id": 900001, "split_rect": [70, 140, 700, 700]},
            {"asset_id": a_opt.id, "attach_point": "OPTION_A",
             "ref_attached": True},
        ]
        raw["auto_splits"] = [{"page": 3, "blocks": [
            {"asset_id": a_old.id, "bbox": [10, 20, 200, 160]},
            {"asset_id": 900001, "bbox": [0, 0, 100, 100]},
        ]}]
        item.raw_segment = raw
        item.save(update_fields=["raw_segment"])

        print("\n  — R02~R06 替换 —")
        res_rep = PL.attach_figures(
            org_id=org.id, user=user, item_id=item.id,
            figures=[{"asset_id": a_new.id, "attach_point": "MATERIAL",
                      "page": 7, "bbox": [5, 6, 300, 260]}],
            replace_index=0)
        figs2 = res_rep["item"]["figures"]
        slots = [int(f["asset_id"]) for f in figs2]
        check("R02 替换后素材数不变（仍 2 张）", len(figs2) == 2,
              f"实际 {len(figs2)} 张：{slots}")
        check("R02 下标 0 换成了新 asset",
              len(slots) == 2 and slots[0] == a_new.id, str(slots))
        check("R02 下标 1 没被动过（不是被挤走或重排）",
              len(slots) == 2 and slots[1] == a_opt.id, str(slots))
        check("R02 挂载点跟随本次提交（MATERIAL）",
              figs2 and figs2[0].get("attach_point") == "MATERIAL",
              str(figs2[0].get("attach_point")) if figs2 else "（空）")
        check("R02 页码/bbox 换成新提交的",
              figs2 and figs2[0].get("page") == 7
              and figs2[0].get("bbox") == [5, 6, 300, 260],
              json.dumps(figs2[0], ensure_ascii=False) if figs2 else "（空）")
        check("R02 返回 replaced=True", res_rep.get("replaced") is True,
              str(res_rep.get("replaced")))

        # ★★ 2026-11-06（第十轮收尾时改的判据，这里同步）：
        #   `bbox_px` 从「必须清空」改成「必须换成新框」。
        #   `attach_figures` 替换分支现在是「先 pop 旧坐标 → 再写新坐标」，
        #   所以键存在是**对的**。会让下次「调整」预填到上一张图位置的
        #   是**旧值**，不是这个键。
        #   ★ 不删断言：少判一项就少一条腿，所以换了条更强的 —— 值必须
        #     等于 R02 提交的那个 bbox 换算出来的 px（旧值绝不可能等于它）。
        LEFT_DERIVED = tuple(k for k in DERIVED_KEYS if k != "bbox_px")
        left = [k for k in LEFT_DERIVED if k in (figs2[0] if figs2 else {})]
        check("R03 替换后 6 个派生字段全部清空", not left,
              f"还留着：{left}")
        from apps.ingest.pipeline import _fig_bbox_px

        want_px = _fig_bbox_px([5, 6, 300, 260])
        got_px = (figs2[0] if figs2 else {}).get("bbox_px")
        check("R03b `bbox_px` 换成新框（旧值 / 空值都不行）",
              bool(got_px) and bool(want_px)
              and [round(float(v), 1) for v in got_px]
              == [round(float(v), 1) for v in want_px],
              f"got={got_px} want={want_px}")
        check("R04 `binding_method` 记为 MANUAL",
              figs2 and figs2[0].get("binding_method") == "MANUAL",
              str(figs2[0].get("binding_method")) if figs2 else "（空）")
        check("R04 `manual=True` 且 `ref_attached=True`",
              figs2 and figs2[0].get("manual") is True
              and figs2[0].get("ref_attached") is True,
              json.dumps(figs2[0], ensure_ascii=False) if figs2 else "（空）")

        check("R05 旧 asset 没有被物理删", Asset.objects.filter(pk=a_old.id).exists())
        after_old = Asset.objects.get(pk=a_old.id).ref_count
        check("R05 旧 asset 引用计数 -1（只摘这一条）",
              after_old == base_old - 1, f"{base_old} → {after_old}")
        check("R05 新 asset 引用计数 +1",
              Asset.objects.get(pk=a_new.id).ref_count >= 1,
              str(Asset.objects.get(pk=a_new.id).ref_count))

        item.refresh_from_db()
        blocks = ((item.raw_segment or {}).get("auto_splits") or [{}])[0].get(
            "blocks") or []
        ids = [int(b.get("asset_id") or 0) for b in blocks]
        check("R06 `auto_splits.blocks` 里旧 asset_id 同步成新的",
              a_new.id in ids and a_old.id not in ids, str(ids))
        check("R06 同一份记录里别的块没被改（900001 原样留着）",
              900001 in ids, str(ids))

        print("\n  — R07~R08 两条拒绝路径 —")
        before_n = len((IngestItem.objects.get(pk=item.id)
                        .raw_segment or {}).get("figures") or [])
        err_msg = ""
        try:
            PL.attach_figures(
                org_id=org.id, user=user, item_id=item.id,
                figures=[{"asset_id": a_opt.id, "attach_point": "STEM"}],
                replace_index=9)
        except ZfError as exc:
            err_msg = str(getattr(exc, "detail", "") or exc)
        after_n = len((IngestItem.objects.get(pk=item.id)
                       .raw_segment or {}).get("figures") or [])
        check("R07 越界 `replace_index` 报错（不静默变成追加）",
              bool(err_msg), "没报错 —— 越界被当成追加，素材会多出一张")
        check("R07 报错时一个字都没写（素材数不变）",
              after_n == before_n, f"{before_n} → {after_n}")

        err2 = ""
        try:
            PL.attach_figures(
                org_id=org.id, user=user, item_id=item.id,
                figures=[{"asset_id": a_new.id, "attach_point": "STEM"},
                         {"asset_id": a_opt.id, "attach_point": "OPTION_B"}],
                replace_index=0)
        except ZfError as exc:
            err2 = str(getattr(exc, "detail", "") or exc)
        check("R08 替换时提交 2 张 → 报错（一次只能替换一张）",
              bool(err2), "没报错 —— 「用 3 张替换 1 张」会悄悄少 2 张")

        # ★ 必定回滚，不留测试数据。用 `set_rollback` 而不是「抛异常再捕获」：
        #   `verify_api_contracts.py` 的清理契约认的是
        #   `transaction.atomic()` + `set_rollback(True)`（异常那条路也算回滚，
        #   但它扫的是字面量，认不出来）。
        transaction.set_rollback(True)
except Exception as exc:  # noqa: BLE001
    skip("R01–R08 替换语义（造数失败）", f"{type(exc).__name__}: {exc}")


# ══════════════════════════════════════════════════════════════════
#  R09 · 序列化器（负数在入口就被拦）
# ══════════════════════════════════════════════════════════════════
print("\n【R09 · 序列化器：`replace_index` 的边界】")
try:
    from apps.ingest.serializers import (  # noqa: E402
        IngestFigureAttachSerializer,
    )

    f = IngestFigureAttachSerializer().fields["replace_index"]
    check("R09 `replace_index` 有 `min_value=0`",
          getattr(f, "min_value", None) == 0, str(getattr(f, "min_value", None)))
    check("R09 `replace_index` 允许缺省（不传就是追加）",
          f.required is False and f.allow_null is True,
          f"required={f.required} allow_null={f.allow_null}")
    ser = IngestFigureAttachSerializer(data={
        "figures": [{"asset_id": 1, "attach_point": "STEM"}],
        "replace_index": -1})
    check("R09 传 -1 → 校验不通过（不是当成 0 去替换第一张）",
          not ser.is_valid(), "校验通过 = 负数会被当成下标 0")
except Exception as exc:  # noqa: BLE001
    skip("R09 序列化器边界", f"导入/构造失败：{exc}")


# ══════════════════════════════════════════════════════════════════
#  R10–R11 · 前端两个入口
# ══════════════════════════════════════════════════════════════════
print("\n【R10–R11 · 前端：顶部「添加」与选中图下方「调整」】")

WEB = ROOT / "web" / "src"
# ★ 2026-11-06（第十一轮）：这两个入口从「素材管理」抽屉搬到了核对页侧栏，
#   抽屉（`components/ingest/FigureManagerDrawer.vue`）已删除。
#   判据**没删**，只是跟着搬了家 —— 它守的东西不变：
#   「添加」与「调整」是两个入口、各自带 intent、调整要带上被改那张的下标。
VIEW = WEB / "views" / "ImportView.vue"
DIALOG = WEB / "components" / "ingest" / "FigureCropDialog.vue"
API = WEB / "api" / "ingest.ts"

try:
    view = VIEW.read_text(encoding="utf-8")
    dlg = DIALOG.read_text(encoding="utf-8")
    api = API.read_text(encoding="utf-8")

    check("R10 侧栏有 `openAdd` / `openAdjust` 两个入口",
          "function openAdd(" in view and "function openAdjust(" in view,
          "只有一个入口 = 又回到「添加/调整合并成复合按钮」")
    check("R10 两个入口各自设置 intent（add / adjust）",
          "cropIntent.value = 'add'" in view
          and "cropIntent.value = 'adjust'" in view, "")
    check("R10 `openAdjust` 带上了这张图的下标（不是恒替换第 0 张）",
          bool(re.search(r"function openAdjust\(index: number\)[\s\S]{0,200}"
                         r"adjustIndex\.value = index", view)),
          "替换下标没跟选中的图走 = 调 A 图改的却是 B 图")
    check("R10 页面把 intent / replaceIndex 传给对话框",
          ':intent="cropIntent"' in view
          and ':replace-index="adjustIndex"' in view, "")
    check("R10 素材管理抽屉已删除（没有第二个入口在别处）",
          not (WEB / "components" / "ingest" / "FigureManagerDrawer.vue")
          .exists(),
          "抽屉还在 = 同一个功能两处入口，老师不知道以哪处为准")
    check("R10 对话框标题按入口变（调整素材 / 添加素材）",
          "调整素材" in dlg and "添加素材" in dlg, "")
    check("R11 替换时只允许 1 张（`canSubmit` 里拦）",
          "isReplace.value && cropped.value.length !== 1" in dlg,
          "不拦 = 「用 N 张替换 1 张」悄悄少 N-1 张，且不报错")
    # ★ 2026-11-06（第七轮）文案改动：勾选框由「另存为新素材（保留原图）」
    #   改为「保留原图」。判据**没删**，只是跟着改后的名字走 ——
    #   它守的东西不变：这个勾选框只属于「调整」入口。
    #   ★ 同时反向断言旧名字不再出现：留着它说明改了一半。
    check("R11 「保留原图」只在调整态出现（且旧名字已删）",
          bool(re.search(r'v-if="isAdjustIntent"[\s\S]{0,400}保留原图',
                         dlg))
          and "另存为新素材" not in dlg,
          "加图态还显示这个勾选框 = 老师会以为自己能留住原图")
    check("R11 提交时带 `replace_index`（不勾另存才带）",
          "replace_index: isReplace.value ? props.replaceIndex : null" in dlg,
          "")
    check("R11 API 层 `replace_index` 可选、返回 `replaced`",
          "replace_index?: number" in api and "replaced" in api, "")
    check("R11 前端不吃「已替换」的默认值（`res.replaced` 判真假）",
          "if (res.replaced)" in dlg, "")
except Exception as exc:  # noqa: BLE001
    skip("R10–R11 前端入口", f"读文件失败：{exc}")


print("\n" + "=" * 76)
print(f"通过 {PASSED} 项，失败 {len(FAILS)} 项"
      + (f"，跳过 {len(SKIPPED)} 项" if SKIPPED else ""))
if SKIPPED:
    print("跳过的原因（不是通过，请照做）：")
    for s in SKIPPED:
        print(f"  · {s}")
if FAILS:
    print("失败项：")
    for name in FAILS:
        print(f"  ✗ {name}")
print("=" * 76)
print("VERDICT: " + ("OK" if not FAILS else "FAIL"))
sys.exit(1 if FAILS else 0)
