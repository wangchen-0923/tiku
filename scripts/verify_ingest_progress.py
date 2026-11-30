"""验收：切题进度**真的**在推进（F2 补 · 2026-11-04）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem ZF_STORAGE_ROOT="D:/tiku/server/.zf-storage" \
    <py3.12> scripts/verify_ingest_progress.py

★★ 修的是什么（真机实测，批次 4392）：

  上传一份 11 页、40 题的卷子，全程 83 秒，界面上**只有 4 次变化**：

      +217ms   上传中 已处理 0        ← 一直重复 5 个样本
      +1168ms  读取文件 已处理 0      ← 一直重复
      +?       切题 0%               ← **停留 77 秒**
      +83s     进度块消失

  根因不是「前端没刷新」，而是后端**整段只有两次写入**：
  `_tick(STAGE_SEGMENT, 0, pages)`（开始时）与 `_tick(..., pages, pages)`
  （切完时）。中间那 77 秒里：

    · 扫描件的**逐页 OCR**（一页 20 秒）没有回调；
    · 视觉兜底是**一次整卷模型调用**（`build_vision_fn` 单条 `_call`），
      期间不可能有「第 N 页」；
    · 配图是**逐页上传**的，但一页都没报。

  修法分两类，都只报真事件：
    1. 有真实分母的（抽取逐页、配图逐页）→ `done/total` 就是页数；
    2. 确实没有分母的（视觉兜底）→ 单独成阶段 `LAYOUT`，`total=0`，
       界面走不确定态 + **真实计时**（`started_at` 到现在），
       **不编造任何中间值**。

判据（每条都能单独失败）：
  P01 `_percent(0, 0)` 必须是 None（0 做除数不许被 `or 1` 糊掉）
  P02 扫描件逐页推进：3 页 → (1,3)(2,3)(3,3)，`total` 恒为 3
  P03 文本层 PDF 逐页推进：条数 == 页数，最后一格 == (pages, pages)
  P04 单页文件（docx）只报一次 `(1, 1)`，不编造中间值
  P05 `segment_questions` **只在**降级到视觉时报 `vision`（Level1 成功时不报）
  P06 `_vision_stage_cb`：回调为 None 时返回 None；未知名字被忽略
  P07 两页带图 PDF 真链路：`SEGMENT` 出现**中间值**（0 < done < pages）
  P08 阶段表自洽：`STAGE_LABELS` 覆盖 `STAGE_ORDER`，`LAYOUT` 在 `SEGMENT` 之后
  P09 同一阶段内 `done` 单调不减，最后一格是 `DONE`
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

logging.disable(logging.CRITICAL)

from apps.ingest import extract as EX  # noqa: E402
from apps.ingest import parse_job as PJ  # noqa: E402
from apps.ingest import pipeline as PL  # noqa: E402
from apps.ingest.segmenter import segment_questions  # noqa: E402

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
    """前提不具备时**显式跳过并写原因** —— 不许用 check(True) 顶替。"""
    SKIPPED.append(f"{name}：{why}")
    print(f"  SKIP  {name}（{why}）")


# ══════════════════════════════════════════════════════════════
#  P01 · 百分比契约
# ══════════════════════════════════════════════════════════════
def p01() -> None:
    print("\n【P01 · `total=0` 时必须给 None】")
    check("`_percent(0, 0)` 是 None（不拿 0 做除数）",
          PJ._percent(0, 0) is None, repr(PJ._percent(0, 0)))
    check("`_percent(5, 0)` 也是 None（done 有值也不行）",
          PJ._percent(5, 0) is None, repr(PJ._percent(5, 0)))
    check("`_percent(0, 11)` == 0.0（真 0%，与 None 语义不同）",
          PJ._percent(0, 11) == 0.0, repr(PJ._percent(0, 11)))
    check("`_percent(7, 11)` == 63.6", PJ._percent(7, 11) == 63.6,
          repr(PJ._percent(7, 11)))
    # ★ 反证：修前那种写法（`or 1`）会把 0/0 算成 0.0，
    #   于是 LAYOUT 阶段的 0% 与「刚开始」不可区分。
    check("反证：`or 1` 的写法会得到 0.0（所以不能用它兜底）",
          round(0 * 100 / (0 or 1), 1) == 0.0)


# ══════════════════════════════════════════════════════════════
#  P02 · 扫描件逐页推进（不装 OCR 引擎，只验回调位置）
# ══════════════════════════════════════════════════════════════
class _FakePix:
    width, height = 100, 200

    def tobytes(self, _kind: str) -> bytes:
        return b"png"


class _FakePage:
    def get_pixmap(self, **_kw) -> _FakePix:
        return _FakePix()


class _FakeDoc:
    """只当 `enumerate` 的对象 + 有 `page_count`，够 `_extract_scanned_pdf` 用。"""

    def __init__(self, n: int) -> None:
        self._pages = [_FakePage() for _ in range(n)]
        self.page_count = n

    def __iter__(self):
        return iter(self._pages)


def p02() -> None:
    print("\n【P02 · 扫描件逐页推进】")
    orig = EX._ocr_text_lines
    EX._ocr_text_lines = lambda data, page=1, with_bbox=False: (
        [f"第{page}页第一行"], [page], [[0, 0, 10, 10]])
    try:
        seen: list[tuple[int, int]] = []
        out = EX._extract_scanned_pdf(
            _FakeDoc(3), progress_cb=lambda d, t: seen.append((d, t)))
    finally:
        EX._ocr_text_lines = orig

    check("3 页 → 回调 3 次", len(seen) == 3, str(seen))
    check("★ 每一格都是「已做完的页数 / 总页数」（1,3)(2,3)(3,3)",
          seen == [(1, 3), (2, 3), (3, 3)], str(seen))
    check("`total` 恒为页数，不是估的",
          all(t == 3 for _d, t in seen), str(seen))
    check("识别出的行数与页数一致", len(out["lines"]) == 3, str(out["lines"]))


# ══════════════════════════════════════════════════════════════
#  P03 / P04 · 真文件的逐页推进
# ══════════════════════════════════════════════════════════════
def _pdf_of(pages: int, *, with_figure: bool = False) -> bytes:
    """造一份文本层 PDF（可带图），用于真链路。"""
    import pymupdf

    doc = pymupdf.open()
    for p in range(1, pages + 1):
        page = doc.new_page(width=595, height=842)
        base = 90
        page.insert_text((72, base), f"{p * 2 - 1}. 第{p}页第一题，如图所示的零件？",
                         fontsize=14, fontname="china-s")
        for i, ch in enumerate("ABCD"):
            page.insert_text((72, base + 30 + i * 25), f"{ch}. 选项{ch}",
                             fontsize=14, fontname="china-s")
        page.insert_text((72, base + 160),
                         f"{p * 2}. 第{p}页第二题，45 钢的平均含碳量约为？",
                         fontsize=14, fontname="china-s")
        for i, ch in enumerate("ABCD"):
            page.insert_text((72, base + 190 + i * 25), f"{ch}. 0.{i}5%",
                             fontsize=14, fontname="china-s")
        if with_figure:
            page.insert_image(pymupdf.Rect(330, base - 40, 470, base + 60),
                              stream=_solid_png(140, 100, (240, 240, 240)))
    return doc.tobytes()


def _solid_png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """最小 PNG（不依赖 Pillow 的编码路径）。"""
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height,
                                         8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def p03() -> None:
    print("\n【P03 · 文本层 PDF 逐页推进】")
    # ★ 用**现造的三页卷**而不是仓库里那 1 页样例：1 页的样本测不出
    #   「逐页」这件事（一页时 0/pages 与 pages/pages 就是同一格）。
    data = _pdf_of(3)
    seen: list[tuple[int, int]] = []
    out = EX.extract_lines(data, "sample.pdf",
                           progress_cb=lambda d, t: seen.append((d, t)))
    pages = int(out.get("pages") or 0)
    if pages <= 0:
        skip("P03 逐页推进", "样本 PDF 读不出页数")
        return
    check(f"回调次数 == 页数（{pages}）", len(seen) == pages,
          f"{len(seen)} 次 / {pages} 页：{seen}")
    check("下一页之前先报上一页，末尾补最后一页",
          seen[-1] == (pages, pages), str(seen[-1]))
    check("`total` 恒定 == 页数", all(t == pages for _d, t in seen),
          str(seen))
    check("`done` 严格递增 1..N",
          [d for d, _t in seen] == list(range(1, pages + 1)), str(seen))


def p04() -> None:
    print("\n【P04 · 单页 docx：按转换后的真实页数报进度】")
    try:
        import docx  # noqa: F401
    except Exception as exc:  # noqa: BLE001
        skip("P04 单页文件", f"python-docx 不可用：{exc}")
        return
    from docx import Document

    d = Document()
    d.add_paragraph("1. 45 钢的平均含碳量约为？")
    d.add_paragraph("A. 0.45%")
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "one.docx"
        d.save(str(p))
        seen: list[tuple[int, int]] = []
        EX.extract_lines(p.read_bytes(), "one.docx",
                         progress_cb=lambda dn, t: seen.append((dn, t)))
    # ★ 2026-11-16 口径变更：docx 不再「只读文字」，而是**先转 PDF 再按 PDF 抽**
    #   （`docx_convert`），进度因而并入 PDF 那套「已读页数 / 真实页数」。
    #   ★ 旧判据 `seen == [(1, 1)]` 守的其实是「不报进度」—— 那是缺陷不是契约：
    #     一份 8 页 Word 卷子转完照样是 8 页，界面该看到 1/8…8/8。
    #   底线不变：**不编造中间值** —— `total` 全程恒定 == 页数、`done` 单调不减、
    #   最后一帧到顶（转换期一帧不报，见 `extract.extract_lines` 的注释）。
    check("docx 报真实页数（收尾到顶、total 不变、done 不倒退）",
          bool(seen) and seen[-1] == (1, 1)
          and all(t == 1 for _d, t in seen)
          and [d_ for d_, _t in seen] == sorted(d_ for d_, _t in seen),
          str(seen))



# ══════════════════════════════════════════════════════════════
#  P05 / P06 · 视觉兜底单独成阶段
# ══════════════════════════════════════════════════════════════
def p05() -> None:
    print("\n【P05 · 只有降级到视觉时才报 `vision`】")
    called: list[str] = []
    # 干净的卷子：Level1 就会通过，模型一次都不该被叫
    lines = []
    for q in range(1, 6):
        lines += [f"{q}. 第{q}题题干，如图所示的零件？"] + [
            f"{c}. 选项{c}" for c in "ABCD"]
    r = segment_questions(lines, page_count=1,
                          stage_cb=lambda name: called.append(name))
    check("Level1 通过 → `stage_cb` 一次都没被调",
          called == [] and r["strategy"] == "TEXT_LAYER",
          f"{called} / {r['strategy']}")

    hit: list[str] = []

    def _fake_vision(_payload: str = "") -> list[dict]:
        return [{"seq": 1, "stem": "视觉切出来的一题", "type": "SINGLE_CHOICE",
                 "options": [{"label": c, "content": "x"} for c in "ABCD"],
                 "line_start": 1, "page": 1}]

    r2 = segment_questions(["这段文字没有题号，正则切不出来"],
                           page_count=1, vision_fn=_fake_vision,
                           stage_cb=lambda name: hit.append(name))
    check("降级到视觉 → 报一次 `vision`", hit == ["vision"],
          f"{hit} / strategy={r2['strategy']}")
    check("视觉阶段只报**开始**，不预发「已完成」",
          hit.count("vision") == 1, str(hit))


def p06() -> None:
    print("\n【P06 · `_vision_stage_cb` 的边界】")
    check("`progress_cb=None` → 返回 None（不构造空回调）",
          PL._vision_stage_cb(None) is None)
    seen: list[tuple[str, int, int]] = []
    cb = PL._vision_stage_cb(lambda s, d, t: seen.append((s, d, t)))
    cb("vision")
    cb("unknown-name")
    check("`vision` → STAGE_LAYOUT(0,0)", seen == [(PL.STAGE_LAYOUT, 0, 0)],
          str(seen))
    check("未知名字被忽略，不抛错", len(seen) == 1, str(seen))


# ══════════════════════════════════════════════════════════════
#  P07 / P09 · 真链路：切题阶段的中间值
# ══════════════════════════════════════════════════════════════
def _run_once(org_id: int, teacher, *, strip_page_progress: bool = False
              ) -> tuple[list[tuple[str, int, int]], int]:
    """跑一次真链路，返回 `(进度序列, batch_id)`。

    `strip_page_progress=True` 时把 `_bind_figures` 的逐页回调掐掉 ——
    那是**修前**的形态，用来证明 P07 的判据真的会红（不是恒真断言）。
    """
    seen: list[tuple[str, int, int]] = []
    orig = PL._bind_figures
    if strip_page_progress:
        def _no_progress(**kw):
            kw["progress_cb"] = None
            return orig(**kw)

        PL._bind_figures = _no_progress
    try:
        res = PL.start_batch(
            org_id=org_id, user=teacher, filename="prog.pdf",
            data=_pdf_of(2, with_figure=True), ai_scope=[],
            purpose=PL.PURPOSE_BANK,
            progress_cb=lambda s, d, t: seen.append((s, d, t)))
    finally:
        PL._bind_figures = orig
    return seen, int(res["batch_id"])


def _cleanup(batch_ids: list[int], org_id: int) -> None:
    """按**本次自建的 id** 清理（不按名字/范围扫）。

    ★ 批次级联会带走 items/pages，但**源文件 asset 不会**：
      它挂在 `file_keys` 上、`ref_count` 为 0，不主动删就是永久孤儿
      （库里有行、盘上有文件，谁也不会再引用它）。
    """
    from apps.ingest import filekeys
    from apps.ingest.models import IngestBatch
    from apps.media.models import Asset
    from apps.media.services import MediaService

    asset_ids: set[int] = set()
    for b in IngestBatch._base_manager.filter(pk__in=batch_ids):
        # ★ 2026-11-09：`file_keys` 是 `[{asset_id, role}]`，不再是裸 id 数组。
        #   这里要**不分角色**全取（清理不能漏掉角色写坏的那条）。
        asset_ids.update(filekeys.all_asset_ids(b.file_keys))
        for it in b.items.all():
            for f in ((it.raw_segment or {}).get("figures") or []):
                if f.get("asset_id"):
                    asset_ids.add(int(f["asset_id"]))
    IngestBatch._base_manager.filter(pk__in=batch_ids).delete()
    for aid in sorted(asset_ids):
        try:
            MediaService.delete_asset(org_id=org_id, asset_id=aid, force=True,
                                      reason="verify_ingest_progress 自建数据清理")
        except Exception:  # noqa: BLE001
            # 已被批次级联删掉的（或本就不存在）不用管；但留一条痕迹。
            print(f"        （asset {aid} 未清理成功，可能已不存在）")
    left = Asset._base_manager.filter(pk__in=sorted(asset_ids),
                                      deleted_at__isnull=True).count()
    print(f"        清理：批次 {len(batch_ids)} 个，asset {len(asset_ids)} 个"
          f"（残留 {left}）")


def p07() -> None:
    print("\n【P07 · 两页带图 PDF：SEGMENT 出现中间值】")
    from django.contrib.auth import get_user_model

    User = get_user_model()
    teacher = User._base_manager.filter(is_active=True).order_by("id").first()
    if teacher is None:
        skip("P07 真链路", "库里没有可用用户")
        return
    org_id = int(teacher.org_id or 1)

    created: list[int] = []
    try:
        seen, bid = _run_once(org_id, teacher)
        created.append(bid)
        # 反证：掐掉逐页回调（= 修前的形态），中间值必须消失
        seen_before, bid2 = _run_once(org_id, teacher,
                                      strip_page_progress=True)
        created.append(bid2)
    except Exception as exc:  # noqa: BLE001
        check("真链路跑通（切题未抛异常）", False, f"{type(exc).__name__}: {exc}")
        return
    finally:
        if created:
            _cleanup(created, org_id)

    stages = [s for s, _d, _t in seen]
    seg = [(d, t) for s, d, t in seen if s == PL.STAGE_SEGMENT]
    ext = [(d, t) for s, d, t in seen if s == PL.STAGE_EXTRACT]
    check("抽取阶段报的是页数（不是 0/0）",
          bool(ext) and ext[-1] == (2, 2), str(ext))
    pages = ext[-1][1] if ext else 0
    mid = [d for d, t in seg if t == pages and 0 < d < pages]
    check("★ SEGMENT 有**中间值**（修前只有 0 和 pages 两端）",
          bool(mid), f"seg={seg} pages={pages}")
    seg_before = [(d, t) for s, d, t in seen_before
                  if s == PL.STAGE_SEGMENT and t == pages]
    check("反证：掐掉逐页回调后中间值消失（判据不是恒真）",
          [d for d, _t in seg_before if 0 < d < pages] == [],
          f"{seg_before}")
    check("SEGMENT 最终走到 pages/pages", seg and seg[-1] == (pages, pages),
          str(seg[-1] if seg else None))
    check("SAVE 报的是题数分母，至少一格",
          any(s == PL.STAGE_SAVE and t > 0 for s, _d, t in seen),
          str([x for x in seen if x[0] == PL.STAGE_SAVE]))
    check("最后一格是 DONE", stages and stages[-1] == PL.STAGE_DONE,
          str(stages[-3:]))

    # P09 放在同一次采样上：同一阶段内 done 不许回退
    bad: list[str] = []
    last: dict[str, int] = {}
    for s, d, _t in seen:
        if s in last and d < last[s] and s != PL.STAGE_LAYOUT:
            bad.append(f"{s}: {last[s]}→{d}")
        last[s] = d
    check("★ 同一阶段内 `done` 单调不减（回退 = 界面会跳回去）",
          bad == [], str(bad))


# ══════════════════════════════════════════════════════════════
#  P08 · 阶段表自洽
# ══════════════════════════════════════════════════════════════
def p08() -> None:
    print("\n【P08 · 阶段表自洽】")
    missing = [s for s in PL.STAGE_ORDER if s not in PL.STAGE_LABELS]
    check("`STAGE_LABELS` 覆盖 `STAGE_ORDER` 全部元素", missing == [],
          str(missing))
    check("`LAYOUT` 有中文标签", PL.STAGE_LABELS.get(PL.STAGE_LAYOUT) == "识别版面",
          str(PL.STAGE_LABELS.get(PL.STAGE_LAYOUT)))
    order = list(PL.STAGE_ORDER)
    check("`LAYOUT` 排在 `SEGMENT` 之后、`SAVE` 之前",
          order.index(PL.STAGE_SEGMENT) < order.index(PL.STAGE_LAYOUT)
          < order.index(PL.STAGE_SAVE), str(order))
    src = (ROOT / "server" / "apps" / "ingest" / "pipeline.py").read_text(
        encoding="utf-8")
    check("调用点真传了抽取进度回调（参数加了不传 = 缺陷原样）",
          "progress_cb=lambda d, t: _tick(STAGE_EXTRACT, d, t)" in src)
    check("调用点真传了视觉阶段回调",
          "stage_cb=_vision_stage_cb(progress_cb)" in src)
    check("`_bind_figures` 逐页推进接在 SEGMENT 上",
          "STAGE_SEGMENT, done, total" in src)


def main() -> int:
    print("=" * 76)
    print("切题进度 · 真推进（F2 补 · 2026-11-04）")
    print("=" * 76)
    p01()
    p02()
    p03()
    p04()
    p05()
    p06()
    p07()
    p08()

    print()
    if SKIPPED:
        print("跳过（前提不具备，已写原因）：")
        for s in SKIPPED:
            print(f"  - {s}")
    if FAILS:
        print(f"VERDICT: FAIL（{PASSED} OK / {len(FAILS)} FAIL）")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print(f"VERDICT: OK（{PASSED} OK / 0 FAIL）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
