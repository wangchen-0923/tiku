"""验收：配图大小（2026-11-10 需求 1）与「AI 增强识别」的降级契约（需求 4）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_figure_scale.py

★★ 需求原文：「题干图支持调整图片大小」，口径是**看+印**
   （连卷面预览 / 组卷 / 导出一起，不只是校对页上看着变了）。
   所以这条链上每一环都得有一条断言，缺一环的后果是
   「老师调了、界面显示 80%、印出来还是 100%」，而且**不报错**：

     `figures[i].display_scale`                   校对态（`set_figure_scale`）
       → `QuestionImage.source_ref.display_scale` 入库（`_attach_figures`）
       → `PaperItem.figure_display_scale`         组卷（`_figure_scales`）
       → `layout.figure_geometry` 的 `width_mm`   排版（PDF/Word 同一份）

判据（S01–S12，每条都能红）：

  S01 `figure_geometry`：`scale=1.0` 与「不传 scale」逐字节相同（存量零影响）
  S02 `scale=0.5` = **原尺寸的一半**（不是「半栏宽」）
  S03 放大到 2.0 也不超版心（不许溢出纸张）
  S04 非法 scale（NaN / 0 / 负数 / 非数字）一律按 1.0，不抛
  S05 `_figure_scale_of`：读不到 / 非法 → 1.0（存量题目读快照不许炸）
  S06 `_figure_scales` 的键是 **image_id**（用 asset_id 会串比例且不报错）
  S07 `_figure_scales` 只收非 1.0（1.0 进字典会让「调过哪张」看不出来）
  S08 `set_figure_scale`：范围 0.2–2.0，越界报错
  S09 `set_figure_scale`：回到 1.0 要**删键**，不留 `display_scale: 1.0`
  S10 `set_figure_scale`：已入库 / 批次已完成 → 拒绝（否则改 raw 不会同步）
  S11 `_attach_figures`：`display_scale` 进了 `QuestionImage.source_ref`
      （★ 唯一建图入口，这里丢了就是整条链断在最前面）
  S12 `resegment.preview` 的降级契约：没走视觉时 `ai.mode='text'`、
      `ai.vision_attempted=False`、`ai.note` 说清原因，且报
      `RESEGMENT_VISION_SKIPPED`；前端 `ingestWarnings.ts` 里必须有这条文案

★ 本脚本**不落库**：所有 DB 入口都打桩（假 `IngestItem` / 假 `QuestionImage`
  的 `objects.create`）。活库造数会让「行数」这类断言随数据漂。
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.common.exceptions import ZfError  # noqa: E402
from apps.ingest import pipeline, resegment  # noqa: E402
from apps.paper import layout, services  # noqa: E402

PASS = 0
FAIL = 0


def check(no: str, label: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {no} {label}" + (f"   {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {no} {label}   {extra}")


# ══════════════════════════════════════════════════════════════
#  排版：scale 的语义
# ══════════════════════════════════════════════════════════════

#: 一张 1000×500 px / 300dpi 的图 = 84.67 × 42.33 mm 原尺寸
_FIG_BASE = {"image_id": 11, "asset_id": 91, "attach_point": "STEM",
             "width_px": 1000, "height_px": 500, "dpi": 300}
_USABLE_W = 160.0
_USABLE_H = 240.0
_CFG: dict[str, Any] = {"base_font_pt": 10.5, "line_spacing": 1.5}


def geom(**over: Any) -> dict[str, Any]:
    fig = dict(_FIG_BASE)
    fig.update(over)
    issues: list[dict[str, Any]] = []
    return layout.figure_geometry(
        fig, seq=1, config=_CFG,
        usable_width_mm=_USABLE_W, usable_height_mm=_USABLE_H,
        margin_mm=10.0, issues=issues,
    )


def main() -> int:
    natural_w = 1000 / 300 * 25.4      # 84.666…
    print(f"\n（原尺寸宽 = {natural_w:.2f} mm，版心宽 = {_USABLE_W} mm）")

    print("\n== S01 scale 缺省 = 1.0：存量试卷零影响 ==")
    a = geom()
    b = geom(scale=1.0)
    check("S01a", "不传 scale 与传 1.0 的宽高完全相同",
          (a["width_mm"], a["height_mm"]) == (b["width_mm"], b["height_mm"]),
          f"{a['width_mm']} vs {b['width_mm']}")
    check("S01b", "1.0 时就是原尺寸（没被版心二次压缩）",
          abs(b["width_mm"] - round(natural_w, 2)) < 0.01, str(b["width_mm"]))

    print("\n== S02 scale = 相对原尺寸，不是「占版心百分比」 ==")
    half = geom(scale=0.5)
    check("S02a", "0.5 → 原尺寸的一半",
          abs(half["width_mm"] - round(natural_w * 0.5, 2)) < 0.02,
          f"{half['width_mm']} vs {round(natural_w * 0.5, 2)}")
    check("S02b", "0.5 不是「半栏宽」（那是旧口径 80mm）",
          abs(half["width_mm"] - 80.0) > 1.0, str(half["width_mm"]))
    check("S02c", "高度同步按比例缩（不是只压宽）",
          abs(half["image_h_mm"] - round(half["width_mm"] * 0.5, 2)) < 0.02,
          str(half["image_h_mm"]))

    print("\n== S03 放大不溢出 ==")
    big = geom(scale=2.0)
    check("S03", "2.0 时被版心宽夹住（不许印到纸外）",
          big["width_mm"] <= _USABLE_W + 1e-6, str(big["width_mm"]))

    print("\n== S04 非法 scale 一律按 1.0，不抛 ==")
    bad = []
    for v in (float("nan"), 0, -1, "abc", None, float("inf")):
        try:
            bad.append((v, geom(scale=v)["width_mm"] if v is not None else geom()["width_mm"]))
        except Exception as exc:  # noqa: BLE001
            bad.append((v, f"raised {type(exc).__name__}"))
    check("S04a", "NaN / 0 / 负数 / 非数字 / None / inf 都不抛",
          all(not isinstance(w, str) for _, w in bad), str(bad))
    check("S04b", "它们全都落回 1.0 的宽度",
          all(abs(float(w) - b["width_mm"]) < 1e-6
              for _, w in bad if not isinstance(w, str)),
          str(bad))

    # ══════════════════════════════════════════════════════════
    print("\n== S05 `_figure_scale_of`：读不到就 1.0 ==")
    check("S05a", "没有 source_ref → 1.0",
          services._figure_scale_of(SimpleNamespace(source_ref=None)) == 1.0)
    check("S05b", "source_ref 里没有这个键 → 1.0",
          services._figure_scale_of(
              SimpleNamespace(source_ref={"page": 1})) == 1.0)
    check("S05c", "值是脏数据 → 1.0（不抛）",
          services._figure_scale_of(
              SimpleNamespace(source_ref={"display_scale": "大"})) == 1.0)
    check("S05d", "0.8 → 0.8",
          services._figure_scale_of(
              SimpleNamespace(source_ref={"display_scale": 0.8})) == 0.8)

    print("\n== S06/S07 `_figure_scales`：键与过滤 ==")
    snap = {"images": [
        {"image_id": 11, "asset_id": 91, "display_scale": 0.8},
        {"image_id": 12, "asset_id": 92, "display_scale": 1.0},
        {"image_id": 13, "asset_id": 93},
    ]}
    sc = services._figure_scales(snap)
    check("S06", "键是 image_id 的字符串（不是 asset_id）",
          sc == {"11": 0.8}, str(sc))
    check("S07", "1.0 与缺省的项都不进字典", len(sc) == 1, str(sc))

    # ══════════════════════════════════════════════════════════
    print("\n== S08–S10 `set_figure_scale` ==")

    class FakeBatch:
        status = "REVIEWING"

        def save(self, **_: Any) -> None:
            self.saved = True

    class FakeItem:
        def __init__(self, figures: list[dict[str, Any]], *,
                     question_id: int | None = None,
                     batch_status: str = "REVIEWING") -> None:
            self.id = 5
            self.question_id = question_id
            self.raw_segment = {"figures": figures}
            self.batch = FakeBatch()
            self.batch.status = batch_status
            self.saved = False

        def save(self, **_: Any) -> None:
            self.saved = True

    def call_scale(item: FakeItem, *, index: int = 0,
                   scale: float = 0.8) -> dict[str, Any]:
        fake_qs = MagicMock()
        fake_qs.filter.return_value.first.return_value = item
        fake_mgr = MagicMock()
        fake_mgr.for_org.return_value = fake_qs
        with patch.object(pipeline, "IngestItem", SimpleNamespace(objects=fake_mgr)):
            return pipeline.set_figure_scale(
                org_id=1, user=None, item_id=item.id, index=index, scale=scale)

    it = FakeItem([{"asset_id": 91, "page": 1}, {"asset_id": 92, "page": 1}])
    res = call_scale(it, index=1, scale=0.8)
    figs = it.raw_segment["figures"]
    check("S08a", "写进 figures[index].display_scale",
          figs[1].get("display_scale") == 0.8, str(figs))
    check("S08b", "其余图一个字没动", "display_scale" not in figs[0], str(figs[0]))
    check("S08c", "返回值带完整的 figures（界面据此刷新）",
          res["figures"] == figs and res["index"] == 1, str(res.keys()))

    errs = []
    for v in (0.1, 2.5, -1):
        try:
            call_scale(FakeItem([{"asset_id": 91}]), scale=v)
        except ZfError as exc:
            errs.append(getattr(exc, "detail", "") or str(exc))
    check("S08d", "越界（0.1 / 2.5 / -1）全部拒绝", len(errs) == 3, str(errs))
    check("S08e", "拒绝理由里写明 100% = 原尺寸（否则老师不知道该填多少）",
          all("原尺寸" in e for e in errs), str(errs))

    it2 = FakeItem([{"asset_id": 91, "display_scale": 0.8}])
    call_scale(it2, index=0, scale=1.0)
    check("S09", "回到 1.0 要删键（不留 display_scale: 1.0）",
          "display_scale" not in it2.raw_segment["figures"][0],
          str(it2.raw_segment["figures"][0]))

    locked = 0
    for it3 in (FakeItem([{"asset_id": 91}], question_id=77),
                FakeItem([{"asset_id": 91}], batch_status="COMPLETED")):
        try:
            call_scale(it3)
        except ZfError:
            locked += 1
    check("S10", "已入库的题 / 已完成的批次都拒绝（改 raw 不会同步）",
          locked == 2, str(locked))

    # ══════════════════════════════════════════════════════════
    print("\n== S11 `_attach_figures`：带进 QuestionImage.source_ref ==")
    created: list[dict[str, Any]] = []

    class FakeQImage:
        objects = SimpleNamespace(create=lambda **kw: created.append(kw))

    q = SimpleNamespace(id=9, sync_figure_counters=lambda: None)
    fake_media = SimpleNamespace(attach=lambda **_: None)
    with patch("apps.questionbank.models.QuestionImage", FakeQImage), \
         patch("apps.media.services.MediaService", fake_media):
        pipeline._attach_figures(org_id=1, question=q, figures=[
            {"asset_id": 91, "page": 1, "bbox": [0, 0, 1, 1], "display_scale": 0.8},
            {"asset_id": 92, "page": 1, "bbox": [0, 0, 1, 1]},
        ])
    check("S11a", "调了两张图（没被静默跳过）", len(created) == 2, str(len(created)))
    check("S11b", "第一张的 source_ref 带 display_scale=0.8",
          (created[0]["source_ref"] or {}).get("display_scale") == 0.8,
          str(created[0]["source_ref"]))
    check("S11c", "没调过的那张**不写** display_scale（存量形状一致）",
          "display_scale" not in (created[1]["source_ref"] or {}),
          str(created[1]["source_ref"]))
    check("S11d", "src_path 仍是 PDF_OBJECT（老师要能分清图的来源）",
          all(c["src_path"] == "PDF_OBJECT" for c in created),
          str({c["src_path"] for c in created}))

    # ══════════════════════════════════════════════════════════
    print("\n== S12「AI 增强识别」的降级契约 ==")

    class NoSourceBatch:
        file_keys = None

    class FakePage:
        page_no = 1
        width = 1000
        height = 1400
        batch = NoSourceBatch()
        lines = [
            {"text": "1. 轴的直径为 phi80h7", "bbox": [100, 100, 600, 140]},
        ]

    r = resegment.preview(
        org_id=1, teacher_id=None, item=SimpleNamespace(id=1),
        page=FakePage(), rect=[90, 90, 620, 200], use_ai=True)
    ai = r["ai"]
    check("S12a", "没有源文件 → 不谎称看过图：mode=text",
          ai.get("mode") == "text", str(ai))
    check("S12b", "vision_attempted=False（区分「没接通」与「接通过但失败」）",
          ai.get("vision_attempted") is False, str(ai))
    check("S12c", "note 说清为什么没走视觉",
          "取不到框内图像" in str(ai.get("note") or ""), str(ai.get("note")))
    check("S12d", "报 RESEGMENT_VISION_SKIPPED（不是 AI_RESEGMENT_FAILED）",
          resegment.W_VISION_SKIPPED in (r.get("warnings") or [])
          and resegment.W_AI_FAILED not in (r.get("warnings") or []),
          str(r.get("warnings")))

    ts = (ROOT / "web/src/constants/ingestWarnings.ts").read_text(encoding="utf-8")
    codes = ["RESEGMENT_VISION_SKIPPED", "FORMAT_NUMBER_CHANGED",
             "FORMAT_SYMBOL_CHANGED", "FORMAT_OPTIONS_LOST",
             "FORMAT_ANSWER_CHANGED", "FORMAT_MODEL_NOTE"]
    missing = [c for c in codes if not re.search(rf"^\s*{c}\s*:", ts, re.M)]
    check("S12e", "后端产的告警码在前端文案表里都有（否则界面显示原始码）",
          not missing, str(missing))

    api = (ROOT / "web/src/api/ingest.ts").read_text(encoding="utf-8")
    check("S12f", "前端 `ResegmentResult.ai` 声明了 mode / vision_attempted / note",
          "vision_attempted" in api and "mode?: 'vision' | 'text' | 'none'" in api,
          "")

    print(f"\n== 合计 {PASS} OK / {FAIL} FAIL ==")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
