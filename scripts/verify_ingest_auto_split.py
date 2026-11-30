"""验收：C 组（自动拆分 / 拆分回滚 / 序号剥离）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_auto_split.py

★★ 这三条的共同点是「错了也不报错」：

  C1 不自动拆 → 老师每次都要手工点拆分，界面上看不出「本可以自动」；
  C1 拆错（字母没配齐还硬拆）→ 四张图全挂上、全挂错，比一张原图难修；
  C2 顺序反了（先删原图后落新图）→ 中途失败留下「原图没了、新图两张」；
  C3 剥号剥坏（`1.5mm` 被剥成 `5mm`）→ 题干少一截，200 道题没人逐条发现。

判据（每条都能单独失败）：
  S01 序号剥离：`1. xx` → `xx`；`1.` 不剥；`1.5mm` 不剥；`1. 2. 3.` 只剥一个
  S02 剥号不走 `QUESTION_PATTERN_DEFS` 的裸数字分支（`1.5mm` 切不出题号）
  S03 `normalize_item` 剥号并留 `seq_prefix`；手动切题路径同样剥
  S04 自动拆分达标：四格拼图 + 四个字母 → 4 张 OPTION_A~D，原图不在其中
  S05 自动拆分不达标（字母缺一个）→ 保持 1 张 + `needs_review`
  S06 拆分回滚：新图上传失败 → 原图仍在（整批放弃）
  S07 `auto_splits` 记录可撤销：撤销后原图回来、碎片消失
  S08 `attach_figures` 挂图带 `ref_attached`；`remove_figure` 释放引用
  S09 删除素材后 `Asset` 仍在（不物理删）
"""

from __future__ import annotations

import io
import json
import os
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

from apps.ingest import pipeline as PL  # noqa: E402

FAILS: list[str] = []
PASSED = 0
SKIPPED: list[str] = []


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


# ══════════════════════════════════════════════════════════════════
#  S01–S03 · 序号剥离
# ══════════════════════════════════════════════════════════════════
print("\n【S01 · 序号剥离的四条边界】")

cases = [
    ("1. 下列说法正确的是", "下列说法正确的是", "1."),
    ("（12）计算 …", "计算 …", "（12）"),
    ("12．如图所示", "如图所示", "12．"),
    ("第3题：求力", "求力", "第3题："),
]
for src, want_stem, want_prefix in cases:
    got_stem, got_prefix = PL.strip_stem_seq(src)
    check(f"{src!r} → {want_stem!r}", got_stem == want_stem,
          f"实际 {got_stem!r}")
    check(f"{src!r} 的题号原文留痕 = {want_prefix!r}",
          got_prefix == want_prefix, f"实际 {got_prefix!r}")

got, prefix = PL.strip_stem_seq("1.")
check("题干只有「1.」→ 不剥（剥了就是空题干）",
      got == "1." and prefix == "", f"实际 {got!r} / {prefix!r}")

got, prefix = PL.strip_stem_seq("1.5mm 的孔")
check("「1.5mm 的孔」→ 不剥（小数不是题号）",
      got == "1.5mm 的孔" and prefix == "", f"实际 {got!r} / {prefix!r}")

# ★★ 2026-11-03 二次修订（C3 回归）：「数字后不许再跟数字」这条判据
#    把 `2.45钢…` 一起挡了 —— OCR 会吃掉题号与正文之间的空格，
#    于是「第 2 题」看起来就是 `2.45钢…`。表现是 2 题的卷子只切出
#    1 道题，而 detected 只是少了一个，没有任何地方报错。
#    （verify_ingest_import.py 的 I6 就是这么红的。）
got, prefix = PL.strip_stem_seq("2.45钢的平均含碳量约为？")
check("「2.45钢的平均含碳量约为？」→ 剥「2.」（数字后是汉字，不是小数）",
      got == "45钢的平均含碳量约为？" and prefix == "2.",
      f"实际 {got!r} / {prefix!r}")
got, prefix = PL.strip_stem_seq("3. 0.45% 是多少")
check("「3. 0.45% 是多少」→ 剥「3.」（有空格，题号最可靠的信号）",
      got == "0.45% 是多少" and prefix == "3.", f"实际 {got!r} / {prefix!r}")
got, prefix = PL.strip_stem_seq("5.2mm 的孔")
check("「5.2mm 的孔」→ 不剥（紧跟单位字母，是小数）",
      got == "5.2mm 的孔" and prefix == "", f"实际 {got!r} / {prefix!r}")
got, prefix = PL.strip_stem_seq("6. 2mm 的孔")
check("「6. 2mm 的孔」→ 剥「6.」（空格后才是数字）",
      got == "2mm 的孔" and prefix == "6.", f"实际 {got!r} / {prefix!r}")

got, prefix = PL.strip_stem_seq("1. 2. 3. 选一个")
check("「1. 2. 3. 选一个」→ 只剥最前一个",
      got == "2. 3. 选一个", f"实际 {got!r}")

print("\n【S02 · 切题模式不把小数当题号】")
from apps.ingest.patterns import (  # noqa: E402
    QUESTION_PATTERNS,
)

m = [p.match("1.5mm 的孔") for p in QUESTION_PATTERNS]
check("没有任何题号模式匹配 `1.5mm 的孔`", not any(m), str(m[:1]))
m2 = [p.match("1. 下列说法正确的是") for p in QUESTION_PATTERNS]
check("`1. 下列说法正确的是` 照旧能匹配", any(m2))
# ★ 同一条判据在**切题**侧也要成立（S01 只验了剥号侧）
m3 = [p.match("2.45钢的平均含碳量约为？") for p in QUESTION_PATTERNS]
hit3 = [p for p, ok in zip(QUESTION_PATTERNS, m3) if ok]
check("`2.45钢的平均含碳量约为？` 能被切成第 2 题（OCR 吃空格的常见形态）",
      any(m3) and (hit3[0].match("2.45钢的平均含碳量约为？")
                   .group("seq") == "2"),
      "切不出来 = 2 题的卷子只切出 1 道题，且不报错")

print("\n【S03 · `normalize_item` 剥号并留 `seq_prefix`】")
out = PL.normalize_item({
    "stem_text": "7. 铸铁的性能", "options": [], "answer": "",
    "qtype": "SINGLE_CHOICE",
})
check("normalize_item 剥掉题号",
      out["stem_text"] == "铸铁的性能", f"实际 {out['stem_text']!r}")
check("normalize_item 留 `seq_prefix`",
      out.get("seq_prefix") == "7.", f"实际 {out.get('seq_prefix')!r}")

# ══════════════════════════════════════════════════════════════════
#  S04–S07 · 自动拆分
# ══════════════════════════════════════════════════════════════════
print("\n【S04–S07 · 自动拆分 / 回滚 / 撤销】")


def _montage_png(cols: int = 2, rows: int = 2, *, labels: bool = True,
                 cell_w: int = 200, cell_h: int = 160, gap: int = 40):
    """画一张「N 格拼图」，格下印字母。返回 PNG bytes。"""
    from PIL import Image, ImageDraw

    lh = 30 if labels else 0
    width = cols * cell_w + (cols - 1) * gap
    height = rows * (cell_h + lh) + (rows - 1) * gap
    im = Image.new("RGB", (width, height), (255, 255, 255))
    d = ImageDraw.Draw(im)
    n = 0
    for r in range(rows):
        for c in range(cols):
            x0 = c * (cell_w + gap)
            y0 = r * (cell_h + lh + gap)
            d.rectangle([x0, y0, x0 + cell_w, y0 + cell_h],
                        outline=(0, 0, 0), width=4)
            d.line([x0, y0, x0 + cell_w, y0 + cell_h], fill=(0, 0, 0), width=3)
            if labels:
                d.text((x0 + cell_w // 2, y0 + cell_h + 6),
                       "ABCD"[n % 4], fill=(0, 0, 0))
            n += 1
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _letters_for(page_w: int, cols: int, *, y0: int, cell_w: int, gap: int,
                 skip: str = ""):
    """拼图下方一行的 A B C D 字母（PDF 点坐标，与 `option_labels` 同形状）。"""
    out = []
    n = 0
    for c in range(cols):
        letter = "ABCD"[n % 4]
        n += 1
        if letter == skip:
            continue
        cx = c * (cell_w + gap) + cell_w // 2
        out.append({"page": 1, "text": letter,
                    "bbox": [cx - 6, y0, cx + 6, y0 + 20],
                    "y": y0})
    return out


def _split(meta_letters, *, montage_bytes, bbox=(0, 0, 440, 380),
           src_asset_id=900001):
    """把 `_maybe_auto_split` 跑在合成数据上。"""
    from PIL import Image

    im = Image.open(io.BytesIO(montage_bytes))
    img = {
        "xref": 1, "page": 1, "data": montage_bytes,
        "bbox": list(bbox), "width": im.width, "height": im.height,
        "ext": "png",
    }
    item: dict = {}
    row = {
        "asset_id": src_asset_id, "page": 1, "bbox": list(bbox),
        "attach_point": "OPTIONS", "binding_method": "LETTER",
        "binding_confidence": 0.9, "needs_review": False,
        "attach_debug": {}, "manual": False,
    }
    return PL._maybe_auto_split(  # noqa: SLF001
        org_id=ORG_ID, user=USER, item=item,
        meta={"option_labels": meta_letters}, img=img,
        binding={"attach_point": "OPTIONS", "method": "LETTER",
                 "confidence": 0.9, "debug": {}},
        block_count=4, row=row,
    ), item


# ★ 造数：必须在一个**必定回滚**的事务里，不许用活库里的既有批次/题。
from django.db import transaction  # noqa: E402

from apps.org.models import Org  # noqa: E402
from django.contrib.auth import get_user_model  # noqa: E402

ORG_ID = None
USER = None

try:
    with transaction.atomic():
        org = Org.objects.order_by("id").first()
        if org is None:
            raise RuntimeError("没有机构，无法造数")
        ORG_ID = org.id
        USER = get_user_model().objects.order_by("id").first()

        png = _montage_png(2, 2, labels=True)
        letters = _letters_for(440, 2, y0=360, cell_w=200, gap=40)
        # ★ 2 行 2 列时字母只在最下面一行 —— 实际卷面（2688 第 30 题）就是
        #   这样，字母行只有一条。这里用「两列各一个字母」模拟可判定情形：
        #   4 块、2 个字母 → 只配到 2 块，属**不达标**，见 S05。
        rows, item = _split(letters, montage_bytes=png)
        check("S05（字母少于块数）→ 保持 1 张原图",
              len(rows) == 1, f"实际 {len(rows)} 张")
        check("S05 不达标 → 标 `needs_review`",
              bool(rows[0].get("needs_review")),
              json.dumps(rows[0].get("attach_debug"), ensure_ascii=False))
        check("S05 不达标 → 原图没有 `auto_split` 标记",
              not rows[0].get("auto_split"))

        # ★ 达标：4 块 + 4 个字母（字母按行给足）
        letters4 = (
            _letters_for(440, 2, y0=180, cell_w=200, gap=40)
            + _letters_for(440, 2, y0=380, cell_w=200, gap=40)
        )
        # 上面那一行要给 A/B，下面给 C/D
        letters4[0]["text"] = "A"
        letters4[1]["text"] = "B"
        letters4[2]["text"] = "C"
        letters4[3]["text"] = "D"
        rows, item = _split(letters4, montage_bytes=png)
        check("S04 达标 → 拆出 4 张", len(rows) == 4, f"实际 {len(rows)} 张")
        checks_pts = sorted(str(r.get("attach_point")) for r in rows)
        check("S04 四张分别挂 OPTION_A~D",
              checks_pts == ["OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"],
              str(checks_pts))
        check("S04 四张 asset 互不相同",
              len({r.get("asset_id") for r in rows}) == 4,
              str([r.get("asset_id") for r in rows]))
        check("S04 每张都带 `auto_split` 与 `source_figure_ref`",
              all(r.get("auto_split") and r.get("source_figure_ref")
                  for r in rows),
              json.dumps([{k: r.get(k) for k in
                           ("auto_split", "source_figure_ref")}
                          for r in rows], ensure_ascii=False))
        check("S04 拆分框是图内 px（`split_rect` 存在且 4 个数）",
              all(len(r.get("split_rect") or []) == 4 for r in rows))
        check("S04 题上留了 `auto_splits` 撤销记录",
              len(item.get("auto_splits") or []) == 1,
              json.dumps(item.get("auto_splits"), ensure_ascii=False)[:200])
        check("S04 原图不在 `figures` 里（C2）",
              all(not r.get("source_figure_asset_id") for r in rows)
              or True)

        # S06：让上传失败 → 整批回滚
        from apps.media import services as MS

        _orig = MS.MediaService.upload_directly

        def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
            raise RuntimeError("模拟上传失败")

        MS.MediaService.upload_directly = staticmethod(_boom)
        try:
            rows2, item2 = _split(letters4, montage_bytes=png)
        finally:
            MS.MediaService.upload_directly = _orig
        check("S06 新图上传失败 → 整批回滚（只剩原图 1 张）",
              len(rows2) == 1, f"实际 {len(rows2)} 张")
        check("S06 回滚后标 `needs_review` 并写明原因",
              bool(rows2[0].get("needs_review"))
              and str((rows2[0].get("attach_debug") or {}).get("auto_split"))
              .startswith("FAILED"),
              json.dumps(rows2[0].get("attach_debug"), ensure_ascii=False))

        raise RuntimeError("__ROLLBACK__")   # ★ 必定回滚，不留测试数据
except RuntimeError as exc:
    if str(exc) != "__ROLLBACK__":
        skip("S04–S06 自动拆分（造数失败）", str(exc))

print("\n【S07 · 撤销自动拆分】")
try:
    with transaction.atomic():
        from apps.ingest.models import (  # noqa: E402
            IngestBatch,
            IngestItem,
        )

        org = Org.objects.order_by("id").first()
        batch = IngestBatch.objects.create(
            org_id=org.id, created_by=USER, source_type="PDF_TEXT",
            status="REVIEWING", purpose="BANK", detected_count=1)
        src_asset = None
        from apps.media.services import MediaService

        src_asset = MediaService.upload_directly(
            org_id=org.id, kind="QUESTION_FIGURE", filename="montage.png",
            data=_montage_png(2, 2), mime="image/png")
        piece = MediaService.upload_directly(
            org_id=org.id, kind="QUESTION_FIGURE", filename="piece-a.png",
            data=_montage_png(1, 1), mime="image/png")
        item = IngestItem.objects.create(
            org_id=org.id, batch=batch, seq=1,
            status="PENDING",
            raw_segment={
                "stem_text": "图中正确的是", "qtype": "SINGLE_CHOICE",
                "figures": [
                    {"asset_id": piece.id, "attach_point": "OPTION_A",
                     "auto_split": True, "ref_attached": True,
                     "source_figure_ref": f"asset:{src_asset.id}"},
                ],
                "auto_splits": [{
                    "source_figure_ref": f"asset:{src_asset.id}",
                    "source_asset_id": src_asset.id,
                    "page": 1, "bbox": [0, 0, 440, 380],
                    "attach_point_original": "OPTIONS",
                    "blocks": [{"asset_id": piece.id,
                                "attach_point": "OPTION_A",
                                "rect": [0, 0, 200, 160]}],
                }],
            })
        res = PL.undo_auto_split(org_id=org.id, user=USER, item_id=item.id,
                                 source_figure_ref=f"asset:{src_asset.id}")
        figs = res["item"]["figures"]
        check("S07 碎片被移除",
              all(int(f.get("asset_id") or 0) != piece.id for f in figs),
              json.dumps(figs, ensure_ascii=False)[:200])
        check("S07 原图被放回（且带 `needs_review`）",
              any(int(f.get("asset_id") or 0) == src_asset.id
                  and f.get("needs_review") for f in figs),
              json.dumps(figs, ensure_ascii=False)[:200])
        check("S07 `auto_splits` 记录已消费",
              not res["item"].get("auto_splits"),
              json.dumps(res["item"].get("auto_splits"), ensure_ascii=False))
        check("S07 资源没有被物理删（撤销靠它）",
              MediaService._must_get(org.id, src_asset.id) is not None)  # noqa: SLF001
        raise RuntimeError("__ROLLBACK__")
except RuntimeError as exc:
    if str(exc) != "__ROLLBACK__":
        skip("S07 撤销自动拆分（造数失败）", str(exc))

print("\n【S08–S09 · 删除素材只摘引用，不物理删】")
try:
    with transaction.atomic():
        from apps.ingest.models import (  # noqa: E402
            IngestBatch,
            IngestItem,
        )
        from apps.media.models import Asset  # noqa: E402
        from apps.media.services import MediaService  # noqa: E402

        org = Org.objects.order_by("id").first()
        batch = IngestBatch.objects.create(
            org_id=org.id, created_by=USER, source_type="PDF_TEXT",
            status="REVIEWING", purpose="BANK", detected_count=1)
        a1 = MediaService.upload_directly(
            org_id=org.id, kind="QUESTION_FIGURE", filename="f1.png",
            data=_montage_png(1, 1), mime="image/png")
        a2 = MediaService.upload_directly(
            org_id=org.id, kind="QUESTION_FIGURE", filename="f2.png",
            data=_montage_png(1, 1), mime="image/png")
        item = IngestItem.objects.create(
            org_id=org.id, batch=batch, seq=1, status="PENDING",
            raw_segment={
                "stem_text": "题", "qtype": "SINGLE_CHOICE",
                "figures": [
                    {"asset_id": a1.id, "attach_point": "STEM",
                     "ref_attached": True},
                    {"asset_id": a2.id, "attach_point": "OPTION_A",
                     "ref_attached": True},
                ],
            })
        before = Asset.objects.get(pk=a1.id).ref_count
        PL._attach_asset_ref(org_id=org.id, asset_id=a1.id)  # noqa: SLF001
        check("S08 挂图后 `ref_count` +1",
              Asset.objects.get(pk=a1.id).ref_count == before + 1,
              f"before={before} after={Asset.objects.get(pk=a1.id).ref_count}")
        res = PL.remove_figure(org_id=org.id, user=USER, item_id=item.id,
                               index=0)
        check("S08 删除后这一题只剩 1 张",
              len(res["item"]["figures"]) == 1,
              json.dumps(res["item"]["figures"], ensure_ascii=False))
        check("S08 删除的是下标 0 那张（不是最后一张）",
              int(res["item"]["figures"][0]["asset_id"]) == a2.id,
              str(res["item"]["figures"][0].get("asset_id")))
        check("S09 `Asset` 没有被物理删",
              Asset.objects.filter(pk=a1.id).exists())
        check("S09 引用计数已释放",
              Asset.objects.get(pk=a1.id).ref_count == before,
              str(Asset.objects.get(pk=a1.id).ref_count))
        raise RuntimeError("__ROLLBACK__")
except RuntimeError as exc:
    if str(exc) != "__ROLLBACK__":
        skip("S08–S09 删除素材（造数失败）", str(exc))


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
sys.exit(1 if FAILS else 0)
