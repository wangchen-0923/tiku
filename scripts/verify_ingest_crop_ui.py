"""验收：框选画布的坐标口径与配图/裁剪交互（P4）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_crop_ui.py

★★ 修的是什么（三件都是「界面上看不出错，只是用起来不对」）：

  框总是缩在左上角一小点：
     `safeW` 只认 `props.width`，而调用方传的是 `detail?.width || 0` ——
     页图元数据是**异步**拿的。在它到位之前图可能已经显示，
     此时 `props.width === 0` → `safeW` 退化成 1 →
     `scale = 显示宽 / 1`（三五百倍）→ 拖出来的框坐标被除到几乎 0。
     但**不报错**，老师会以为是识别不准。
  配图与裁剪是两件事，却只有一个按钮：
     「框选配图」是**新裁一张**，「裁剪」是把**已裁出的那张再切细**
     （四格拼图 → 四个选项图）。合成一个按钮时，老师点了「配图」
     却在改已有的图，越改越乱。
  删配图一点就没了：
     配图只能从原卷**重新裁**才能回来，而 × 就贴在图角上。
     误触一次就得重新框一遍，且没有确认。

判据（每条都能单独失败）：
  C01 缩放：`naturalWidth` 优先，prop 只作兜底
  C02 换页清空旧尺寸（新图加载失败时不许沿用上一页的宽高）
  C03 图尺寸未知时不接框（宁可不动，也不画一个错框）
  C04 配图区两个按钮：「+ 框选配图」新增 / 「裁剪」切细
  C05 裁剪按钮带 `disabled` 且 `title` 就是禁用原因
  C06 禁用原因有文案（不是灰按钮干瞪眼）
  C07 删配图有二次确认
  C08 「切细」走 `suggestMontage` + `cropFiguresBatch`（几何只有一份实现）
  C09 `FigureSlot` 记 `page` + `rect`（没有它裁剪无从下手）
  C10 后端两个接口真的在路由表里（前端接了、后端没挂的情况不报错）
  C11 2688 的配图数量与可切性：至少有一张判为可切（切细按钮有意义）

★ 这一组是**前端结构断言**：Vue 组件里的函数无法在这里执行。
  行为验证要真机（启动前后端 → 框一次 → 比对坐标），
  本脚本在末尾显式 skip 并写明，不假装通过。
"""

from __future__ import annotations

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

CANVAS = ROOT / "web" / "src" / "components" / "ingest" / "SelectionCanvas.vue"
ENTRY = ROOT / "web" / "src" / "views" / "ExamEntryView.vue"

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


if not CANVAS.exists() or not ENTRY.exists():
    print(f"找不到前端文件：{CANVAS} / {ENTRY}")
    raise SystemExit(1)

canvas = CANVAS.read_text(encoding="utf-8")
entry = ENTRY.read_text(encoding="utf-8")

# ══════════════════════════════════════════════════════════════════
print("\nC01 缩放：naturalWidth 优先")


def _block(src: str, start: str, end: str) -> str:
    i = src.find(start)
    if i < 0:
        return ""
    j = src.find(end, i)
    return src[i: j if j > 0 else i + 1200]


safe_w = _block(canvas, "const safeW = computed(", "const safeH = computed(")
check("★★ `safeW` 里出现 `naturalW`", "naturalW" in safe_w, safe_w[:160])
check("★★ `naturalW` 在 prop 之前判断（顺序反了等于没改）",
      safe_w.find("naturalW") < safe_w.find("props.width")
      if "props.width" in safe_w and "naturalW" in safe_w else False,
      safe_w[:200])

tonative = _block(canvas, "function toImagePoint", "function clampPoint")
check("★★ `scale` 仍是「显示宽 / 图宽」",
      re.search(r"r\.width\s*/\s*safeW\.value", tonative) is not None,
      tonative[:220])

# ══════════════════════════════════════════════════════════════════
print("\nC02 换页清空旧尺寸")
check("★★ 记录 natural 尺寸的 `onImgLoad` 存在",
      "function onImgLoad" in canvas and "naturalWidth" in canvas)
check("★ 模板上真的挂了 `@load`（函数写了不挂等于没有）",
      '@load="onImgLoad"' in canvas, "")
watch_blk = _block(canvas, "watch(() => props.src", "onBeforeUnmount(")
check("★★ `src` 变化时把旧尺寸清 0（新图加载失败时不许沿用上一页的宽高）",
      "naturalW.value = 0" in watch_blk and "naturalH.value = 0" in watch_blk,
      watch_blk[:200])

# ══════════════════════════════════════════════════════════════════
print("\nC03 尺寸未知时不接框")
down = _block(canvas, "function onPointerDown", "function onPointerMove")
check("★★ 拖框前检查图尺寸（没有尺寸时算出来的坐标一定是错的）",
      "naturalW.value > 0" in down and "props.width > 0" in down,
      down[:240])

# ══════════════════════════════════════════════════════════════════
print("\nC04 两个按钮各管一件事")
check("★★ 有「框选配图」（新增）", "框选配图" in entry, "")
check("★★ 有「裁剪」（切细）", re.search(r">\s*裁剪\s*<", entry) is not None, "")
check("★ 两个按钮不再是同一个 `setMode('FIGURE')`",
      entry.count('@click="setMode(\'FIGURE\')"') == 1,
      str(entry.count('@click="setMode(\'FIGURE\')"')))

# ══════════════════════════════════════════════════════════════════
print("\nC05 裁剪按钮的禁用与原因")
m = re.search(r":disabled=\"!!cropDisabledReason\"[^>]*", entry)
check("★★ 裁剪按钮绑了 `disabled`", m is not None, "")
check("★★ 按钮 `title` 就是禁用原因（灰按钮要能解释自己）",
      ':title="cropDisabledReason' in entry, "")
reason_blk = _block(entry, "const cropDisabledReason = computed(", "})")
check("★ 没有原卷 → 有原因文案", "原卷" in reason_blk, reason_blk[:200])
check("★ 没有配图 → 有原因文案且指向「框选配图」",
      "配图" in reason_blk and "框选配图" in reason_blk, reason_blk[:240])
check("★ 禁用原因画在页面上（不只靠 title）",
      "cropDisabledReason" in entry and "is-warn" in entry, "")

# ══════════════════════════════════════════════════════════════════
print("\nC06 删配图二次确认")
rm = _block(entry, "async function removeFigure", "function resetForm")
check("★★ `removeFigure` 里有 `ElMessageBox.confirm`",
      "ElMessageBox.confirm" in rm, rm[:200])
check("★ 确认文案说清「删了要重新框」", "重新框" in rm, rm[:300])
check("★ 取消时不删（`catch` 里 `return`）",
      re.search(r"catch\s*\{\s*return\s*\}", rm) is not None, "")
check("★ 删完把配图框也重画（否则被删那张的框还留在画布上）",
      "tone !== 'figure'" in rm, "")
check("★ `objectURL` 只在确认之后 revoke",
      rm.find("ElMessageBox.confirm") < rm.find("revokeObjectURL"), "")

# ══════════════════════════════════════════════════════════════════
print("\nC07 「切细」走后端判据")
sp = _block(entry, "async function splitFigure", "async function removeFigure")
check("★★ 调 `suggestMontage`（几何只有一份实现）",
      "suggestMontage(" in sp, sp[:200])
check("★★ 调 `cropFiguresBatch` 批量裁", "cropFiguresBatch(" in sp, "")
check("★ 不可切时只提示、不裁（不许凭空产出 1 块）",
      "is_montage" in sp and "blocks.length < 2" in sp, "")
check("★ 替换前先备份旧图，成功后 revoke（中途抛异常会变裂图）",
      "const old = figures.value[i]" in sp
      and sp.find("const old") < sp.find("revokeObjectURL"), "")
check("★ 切的块数由后端给，前端不写死 4",
      not re.search(r"rects:\s*\[\[", sp), "")

# ══════════════════════════════════════════════════════════════════
print("\nC08 FigureSlot 记 page/rect")
slot = _block(entry, "interface FigureSlot", "}")
check("★★ `FigureSlot` 有 `page`", re.search(r"\bpage:\s*number", slot) is not None,
      slot[:220])
check("★★ `FigureSlot` 有 `rect`", re.search(r"\brect:\s*number\[\]", slot)
      is not None, slot[:220])
crop_fn = _block(entry, "async function doCrop", "function applyRecognize")
check("★ 裁图时把 `page` 与 `rect` 一起存进配图槽",
      "page: pageNo.value" in crop_fn and "rect," in crop_fn, crop_fn[:260])

# ══════════════════════════════════════════════════════════════════
print("\nC09 后端接口真的在路由表里")
try:
    from django.urls import get_resolver

    patterns: list[str] = []

    def walk(ps, prefix=""):
        for p in ps:
            if hasattr(p, "url_patterns"):
                walk(p.url_patterns, prefix + str(p.pattern))
            else:
                patterns.append(prefix + str(p.pattern))

    walk(get_resolver().url_patterns)
    joined = "\n".join(patterns)
    check("★★ `/figures/suggest/` 存在（前端接了、后端没挂的情况不报错）",
          "figures/suggest" in joined, "")
    check("★★ `/figures/batch/` 存在", "figures/batch" in joined, "")
except Exception as exc:  # noqa: BLE001
    skip("后端路由", f"路由表读不到：{exc}")

# ══════════════════════════════════════════════════════════════════
print("\nC10 2688 的配图可切性")
try:
    from apps.ingest.models import IngestBatch
    from apps.media.models import Asset
    from apps.media.storage import get_backend
    from apps.ingest import extract, pipeline

    batch = IngestBatch.objects.filter(pk=2688).first()
    asset = None
    if batch is not None:
        # ★ 2026-11-09：`file_keys` 是 `[{asset_id, role}]`（旧数据是裸 id），
        #   统一走 `filekeys.paper_asset_ids()` 双读 —— 直接 `keys[0]`
        #   在新批次上会拿到 dict。
        from apps.ingest import filekeys

        keys = filekeys.paper_asset_ids(batch.file_keys)
        asset = Asset.objects.filter(pk=keys[0]).first() if keys else None
    if batch is None or asset is None:
        skip("2688 配图可切性", "批次 2688 或其源文件不在本库")
    else:
        raw = get_backend().get(asset.oss_key)
        meta = extract.extract_lines(
            raw, (batch.parse_log or {}).get("filename") or "p.pdf")["meta"]
        blk = pipeline._figure_block_counts(meta["images"])
        montage = [i for i, n in enumerate(blk) if n >= 2]
        check("★ 至少一张图判为「可切」（否则「裁剪」按钮永远没东西可切）",
              bool(montage), f"可切 {len(montage)} 张 / 共 {len(blk)} 张")
        check("★ 题干图不会被判成可切（否则切了就把题干图切碎）",
              all(n == 0 or n >= 2 for n in blk), str(sorted(set(blk))))
except Exception as exc:  # noqa: BLE001
    skip("2688 配图可切性", f"库/源文件不可用：{exc}")

# ══════════════════════════════════════════════════════════════════
skip("真机框选坐标比对",
     "需要同时起前后端（5173 + 8001）在浏览器里框一次；"
     "本脚本只做前端结构断言，不假装验证了像素级坐标")

print("\n" + "=" * 76)
print(f"通过 {PASSED} / 失败 {len(FAILS)} / 跳过 {len(SKIPPED)}")
if FAILS:
    print("失败项：")
    for f in FAILS:
        print("   -", f)
if SKIPPED:
    print("跳过项：")
    for s in SKIPPED:
        print("   -", s)
print("=" * 76)

if __name__ == "__main__":
    raise SystemExit(1 if FAILS else 0)
