"""验收：Word 试卷的**配图与裁题页**（2026-11-16）。

    <py3.12> scripts/verify_ingest_docx_render.py

**这一轮修的是什么**

  老师反馈「上传 Word 版试卷时，题干或选项图片获取不到、裁题功能无效、
  识别不到裁题页面」。三条症状同一个根因：

  `extract._extract_docx` 用 python-docx **只读段落与表格的文字**，
  返回的 `meta` 里既没有 `images`、也没有 `line_bboxes`，`pages` 恒为 1。
  于是：

    ① `pipeline` 的配图归属（`images = meta.get("images") or []`）拿到空表
       → 每道题 `figures` 恒为 `[]`；
    ② `pages.lines_per_page` 判「既无 px 也无 pts」直接返回空页表
       → **不建 `IngestPage` 行**；
    ③ 页图接口因此报「没有第 N 页」→ 裁题 / 框选 / 重新切题全打不开，
       界面只说「这一页没有可用页图」。

  实测一份真实 Word 卷子（批次 10448）：`word/media` 里有 9 张题图 + 5 个
  WMF 公式，27 道题的 `figures` **全是 `[]`**；第 12、15 题（四个选项都是
  图片）选项数为 **0**；第 26 题题干变成「已知轴为 mm，孔为 mm」。
  3 个 DOCX 批次的 `ingest_page` 行数**全部为 0**（只有 PDF 批次有页表）。

**修法**

  Word 不再直接读文字，而是**先转成 PDF 排版**（`docx_convert`），
  再走 `_extract_pdf` —— 后者本来就能一次产全 images / line_bboxes /
  page_heights / anchors / captions / option_labels，下游的配图归属、
  页表吸附、框选裁题、卷面预览全是现成逻辑，一行都没改。

**判据**

  D01 转换后端可用（LibreOffice / Word COM / PowerShell+Word 任一）
  D02 docx → PDF 的页数 ≥ 2（恒为 1 就说明根本没转）
  D03 转换产物是 PDF（文件头 `%PDF-`），不是把 docx 原样返回
  D04 `_extract_docx` 产出 `meta["images"]` 非空（这是「图片获取不到」的正解）
  D05 `line_bboxes` 与 `lines` **等长**且非空（页表的前提）
  D06 `pages` 不再恒为 1
  D07 `lines_per_page` 摊出 ≥2 页、每页有行，且 bbox 已换算成**图 px**
  D08 `meta["kind"]` 仍是 `PDF`（下游只有 `PDF_SCANNED` 一个分支，
      冒充 DOCX 会绕开那些判据）；来源记在 `source_kind`
  D09 转换不可用时**抛明确错误**，不静默退回「只读文字」
  D10 `filekeys` 认 `PAPER_PDF` 角色，且 `PAPER` 恒排第一（页图取「第一份试卷」）
  D11 `pages.ensure_page_asset` 优先取渲染件，缺渲染件时现转一次
  D12 前端上传卡片对 Word 说明「会先转 PDF 排版」（否则老师当卡死）
  D12b 上传框能选的每种格式后端都认（`.doc` 不能「界面能选、后端说不支持」）
  D13 端到端：真跑 `start_batch` → `IngestPage` 行数 == 页数，
      且题目 `figures` 非空、图归属到**题干后面那道题**
  D13g Word 转换件**跳过 L2 版面聚类**（不跳的话 27 题会被并成 7 题）
  D15 渲染件在**切题之前**落库（视觉兜底要读页图，否则多转一次 25 秒）

★ 造数全在 `transaction.atomic()` + `set_rollback(True)` 里：
  批次 / 题目 / 页表一定回滚。**存储里的源文件与页图不回滚**（几百 KB），
  这是项目既有验收脚本的共同代价。
★ 不调模型：`ai_scope=[]`，`start_batch` 本来就不调模型。
"""

from __future__ import annotations

import io
import os
import re
import sys
import time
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

from django.db import connection, transaction  # noqa: E402

from apps.ingest import docx_convert, extract, filekeys, pages  # noqa: E402

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════
#  造一份**含图**的 Word 试卷
# ══════════════════════════════════════════════════════════════


def _figure_png() -> bytes:
    """画一张有黑线的 PNG。

    ★ 不能是全白图：Word 转 PDF 时纯白小图会被优化掉，
      于是「图抽到了没有」这件事测不出来（假绿）。
    """
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (320, 160), (255, 255, 255))
    d = ImageDraw.Draw(im)
    d.rectangle([10, 10, 310, 150], outline=(0, 0, 0), width=3)
    d.line([20, 80, 300, 80], fill=(0, 0, 0), width=2)
    for x in range(20, 300, 20):
        d.line([x, 60, x, 100], fill=(0, 0, 0), width=1)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def build_docx() -> bytes:
    """两道选择题 + 第 2 题后面紧跟一张图。

    ★ 图**独立成段**、紧跟在第 2 题题干之后：这正是真实卷子里最常见的形态，
      也是「顺序规则」（图在题号 N 与 N+1 之间 → 归属 N）要测的场景。
    """
    import docx
    from docx.shared import Inches

    doc = docx.Document()
    doc.add_paragraph("一、单项选择题（本大题共2小题，每小题3分）")
    doc.add_paragraph("1.下列量具中，用来测量孔径的是_____")
    doc.add_paragraph("A.游标卡尺 B.内径千分尺 C.外径千分尺 D.钢直尺")
    doc.add_paragraph("2.观察下图所示量具，该量具的读数为_____")
    doc.add_picture(io.BytesIO(_figure_png()), width=Inches(2.2))
    doc.add_paragraph("A.10.00mm B.10.02mm C.10.20mm D.10.22mm")
    doc.add_paragraph("3.游标卡尺的分度值有_____三种。")
    # ★ 必须真的分页：只有一页时「页表摊不开」测不出来 ——
    #   而页表为空正是「裁题页打不开」的直接原因。分页符是最稳的造法
    #   （靠内容长度自然分页会随字体变化，本地过、换机器红）。
    doc.add_page_break()
    doc.add_paragraph("4.百分表校正后，测量杆沿轴线方向的移动量称为_____。")
    doc.add_paragraph("A.示值 B.行程 C.量程 D.分度值")
    doc.add_paragraph("5.外径千分尺的读数精度通常为_____mm。")
    doc.add_paragraph("A.0.1 B.0.05 C.0.02 D.0.01")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════
#  D01–D03 · 转换层本身
# ══════════════════════════════════════════════════════════════


def part_convert(docx_bytes: bytes) -> tuple[bytes, bool]:
    print("\n【D01–D03 · docx → PDF 转换层】")
    backend = docx_convert.detect_backend()
    check("D01 转换后端可用", bool(backend),
          f"backend={backend or '(无)'}；"
          "需要 LibreOffice（soffice）或装了 Word 的 Windows"
          "（pywin32 或 PowerShell 任一）")

    if not backend:
        # ★ 不 check(True) 顶替：转换类判据在缺后端时**必须红**，
        #   因为这台机器上「Word 导入」这个功能真的不可用。
        print("  — 后续转换类判据跳过（后端不可用）")
        return b"", False

    try:
        pdf = docx_convert.docx_to_pdf(docx_bytes, "验收试卷.docx")
    except docx_convert.DocxConvertError as exc:
        check("D02 转换成功并给出多页 PDF", False, f"{exc.code}: {exc.detail}")
        return b"", False

    n_pages = docx_convert._count_pages(pdf)
    check("D02 docx→PDF 页数 ≥ 2", n_pages >= 2, f"页数={n_pages}")
    check("D03 产物是 PDF（文件头 %PDF-）",
          pdf[:5] == b"%PDF-", f"head={pdf[:8]!r}")
    return pdf, True


# ══════════════════════════════════════════════════════════════
#  D04–D08 · 抽取产出（图片 / 行坐标 / 页数 / kind）
# ══════════════════════════════════════════════════════════════


def part_extract(docx_bytes: bytes, ok_backend: bool) -> None:
    print("\n【D04–D08 · 抽取产出：图片与行坐标】")
    from apps.ingest.extract import extract_lines

    if not ok_backend:
        print("  — 跳过（无转换后端）")
        return

    out = extract_lines(docx_bytes, "验收试卷.docx")
    meta = out.get("meta") or {}
    lines = out.get("lines") or []

    images = meta.get("images") or []
    check("D04 抽到内嵌图片（meta.images 非空）",
          len(images) >= 1, f"images={len(images)}")

    bboxes = meta.get("line_bboxes") or []
    check("D05 line_bboxes 与 lines 等长且非空",
          bool(lines) and len(bboxes) == len(lines),
          f"lines={len(lines)} bboxes={len(bboxes)}")

    check("D06 pages 不再恒为 1",
          int(out.get("pages") or 0) >= 2, f"pages={out.get('pages')}")

    # D07 页表：这是「裁题页打不开」的正解
    rows = pages.lines_per_page(
        lines=lines, page_of=meta.get("page_of") or [],
        bboxes_px=None, bboxes_pts=bboxes or None)
    per_page = [len(v) for _k, v in sorted(rows.items())]
    has_rows = bool(rows) and all(n > 0 for n in per_page)
    check("D07 lines_per_page 摊出多页且每页有行",
          len(rows) >= 2 and has_rows,
          f"页数={len(rows)} 每页行数={per_page}")
    if rows:
        first = sorted(rows.items())[0][1][0]
        # ★ bbox 必须是**图 px**：`rect_pts_to_px` 乘了 dpi/72（≈2.78）。
        #   若哪天有人把换算删了，pt 值会小 2.78 倍 —— 页面上框选整体偏移，
        #   而接口仍然 200。用「行宽 > 600px」这个量级把它们分开。
        width_px = first["bbox"][2] - first["bbox"][0]
        check("D07b 行 bbox 已换算成图 px（不是 PDF 点）",
              width_px > 600, f"首行宽={width_px:.1f}px")

    check("D08 源类型记在 source_kind，kind 仍是 PDF",
          meta.get("source_kind") == "DOCX" and meta.get("kind") in (
              "PDF", "PDF_SCANNED"),
          f"kind={meta.get('kind')} source_kind={meta.get('source_kind')}")


# ══════════════════════════════════════════════════════════════
#  D09 · 转换不可用时不许静默降级
# ══════════════════════════════════════════════════════════════


def part_no_silent_fallback(docx_bytes: bytes) -> None:
    print("\n【D09 · 转换不可用 → 明确报错，不静默只读文字】")
    from apps.ingest.extract import ExtractError, extract_lines

    old = os.environ.get("ZF_DOCX_RENDER")
    os.environ["ZF_DOCX_RENDER"] = "off"
    try:
        try:
            out = extract_lines(docx_bytes, "验收试卷.docx")
            check("D09 转换关闭时抛错（而不是返回纯文字）", False,
                  f"没抛错，返回了 {len(out.get('lines') or [])} 行文字")
        except ExtractError as exc:
            # ★ 关键不是"有没有报错"，而是**报的是不是这条**：
            #   报成 EMPTY_DOCUMENT 会把老师引去怀疑文件是空的。
            check("D09 转换关闭时抛 DISABLED（而不是返回纯文字）",
                  exc.code == "DISABLED", f"code={exc.code} detail={exc.detail[:60]}")
    finally:
        if old is None:
            os.environ.pop("ZF_DOCX_RENDER", None)
        else:
            os.environ["ZF_DOCX_RENDER"] = old


# ══════════════════════════════════════════════════════════════
#  D10–D12 · 契约与前端
# ══════════════════════════════════════════════════════════════


def part_contract() -> None:
    print("\n【D10–D12 · filekeys 角色 / 页图取件 / 前端提示】")
    keys = filekeys.append([], 11, filekeys.ROLE_PAPER)
    keys = filekeys.append(keys, 22, filekeys.ROLE_ANSWER)
    keys = filekeys.append(keys, 33, filekeys.ROLE_PAPER_PDF)
    check("D10 PAPER_PDF 被认出、且 PAPER 恒排第一",
          filekeys.render_asset_ids(keys) == [33]
          and keys[0]["role"] == filekeys.ROLE_PAPER
          and filekeys.paper_asset_ids(keys) == [11],
          f"keys={keys}")

    src = read("server/apps/ingest/pages.py")
    # ★ 顺序不能反：先 PAPER_PDF，再 PAPER。反了就会拿原 .docx 去渲染 ——
    #   PyMuPDF 能出页，但**内嵌图片全丢**，页图上第 12 题下面一片空白。
    check("D11 ensure_page_asset 优先取渲染件、缺件时现转",
          "render_asset_ids(batch.file_keys)" in src
          and "keys = render_ids or filekeys.paper_asset_ids" in src
          and "ensure_pdf(" in src,
          "渲染件优先 + ensure_pdf 兜底")

    imp = read("web/src/views/ImportView.vue")
    check("D12 前端对 Word 说明「会先转 PDF 排版」",
          "转成 PDF 排版" in imp and "isWordFile" in imp,
          "上传卡片有提示，且按扩展名判断")

    # ★ 2026-11-16 补：`<input accept>` 里一直写着 `.doc`，而 `_EXT_MAP` 没有它
    #   —— 老师选中 .doc 会得到「不支持的文件类型 .doc」，界面允许、后端不认。
    #   两处白名单（模板 accept / 后端 _EXT_MAP）必须能证明相等：
    #   只取「试卷文件」那一组（带 .webp 的），答案文件那组（.txt）走 answerkey，
    #   不归 `extract` 管，比了会误报。
    accepts = re.findall(r'accept="([^"]+)"', imp)
    paper_accepts = [a for a in accepts if ".webp" in a]
    missing: list[str] = []
    for a in paper_accepts:
        for ext in [x.strip() for x in a.split(",") if x.strip()]:
            try:
                extract.detect_source_type("probe" + ext)
            except Exception:  # noqa: BLE001 — 认不出就是缺映射
                missing.append(ext)
    check("D12b 上传框能选的每种格式后端都认（.doc 不缺）",
          bool(paper_accepts) and not missing,
          f"试卷 accept 组={len(paper_accepts)} 认不出={missing or '无'}")

    # ★ 顺序不能反：视觉兜底（L3）要读页图，页图渲染靠 `batch.file_keys`
    #   找源文件。渲染件若等到切完题才写，L3 就会拿原始 .docx 现转一次
    #   —— 又是 25 秒，而结果与刚转好的那份一模一样。
    #   ★ 用**实测耗时**判，不用源码先后：`segment_questions` 的调用点在
    #     `_segment_document` 里（函数定义处，源码靠前），而执行发生在
    #     `start_batch` 中段（源码靠后）—— 按源码 index 比会判反。


# ══════════════════════════════════════════════════════════════
#  D13 · 端到端：真跑一次切题
# ══════════════════════════════════════════════════════════════


def part_end_to_end(docx_bytes: bytes, ok_backend: bool) -> None:
    print("\n【D13 · 端到端：真跑 start_batch → 页表 + 配图归属】")
    if not ok_backend:
        print("  — 跳过（无转换后端）")
        return

    from apps.accounts.models import User
    from apps.ingest import pipeline
    from apps.ingest.models import IngestBatch, IngestItem, IngestPage

    user = (User._base_manager.filter(org_id=1, is_active=True)
            .order_by("id").first())
    if user is None:
        check("D13 端到端切题（需要有 org=1 的用户）", False, "库里没有可用用户")
        return

    with transaction.atomic():
        res = pipeline.start_batch(
            org_id=1, user=user, filename="验收试卷.docx", data=docx_bytes,
            ai_scope=[], purpose="BANK", progress_cb=None)
        batch_id = int(res["batch_id"])
        batch = IngestBatch.objects.get(pk=batch_id)
        page_rows = list(IngestPage.objects.filter(batch=batch))
        items = list(IngestItem.objects.filter(batch=batch).order_by("seq"))

        check("D13a 建出了 IngestPage 行（裁题页的底座）",
              len(page_rows) >= 2,
              f"页表 {len(page_rows)} 行 / 抽取报 {res.get('pages')} 页")
        check("D13b 页表行数与抽取页数一致",
              len(page_rows) == int(res.get("pages") or 0),
              f"{len(page_rows)} vs {res.get('pages')}")
        check("D13c 每页都有行（能吸附）",
              all(len(p.lines or []) > 0 for p in page_rows),
              f"每页行数={[len(p.lines or []) for p in page_rows]}")

        fig_items = [(it.seq, len(it.raw_segment.get("figures") or []))
                     for it in items]
        with_fig = [s for s, n in fig_items if n]
        check("D13d 配图归属到了题目（figures 非空）",
              bool(with_fig), f"各题图数={fig_items}")

        # ★ 图独立成段、紧跟在第 2 题题干后 → 顺序规则应归给第 2 题。
        #   归到第 1 或第 3 题都不算「图丢了」，但归属错了入库后会挂到
        #   别的题上，且不报错 —— 所以这里查的是**归对**，不只是「归到了」。
        check("D13e 图归属到它前面那道题（顺序规则）",
              with_fig == [2], f"有图的题={with_fig}（期望 [2]）")

        # 渲染件留档：页图渲染不该每次现转 Word
        check("D13f 转换产物留档为 PAPER_PDF",
              filekeys.render_asset_ids(batch.file_keys) != [],
              f"file_keys={batch.file_keys}")

        # ★★ Word 转换件跳过 L2（版面聚类）。
        #   实测：不跳的话 27 题被并成 8 个大块，而这 8 块的 `qtype`
        #   是空串 → `quality_gate` 的逐题检查整段跳过 → 错块被判「合格」
        #   → 最终只剩 7 题，且每道题里混进了别的题。
        attempts = (batch.parse_log or {}).get("attempts") or []
        l2 = [a for a in attempts if a.get("level") == 2]
        l2_skipped = bool(l2) and int(l2[0].get("count") or 0) == 0
        check("D13g Word 转换件不走 L2 版面聚类（不静默：attempts 有记录）",
              l2_skipped,
              f"L2={l2[0] if l2 else '缺'}")

        # ★★ D15：页图渲染不该再转一次 Word。
        #   要判的是「渲染件在**切题之前**就落库了」—— 因为视觉兜底（L3）
        #   要读页图，而它跑在切题里。落库若晚一步，L3 就会拿原始 .docx
        #   现转一次（25 秒），结果却与刚转好的那份逐字节相同。
        #   ★ 只能实测耗时：源码先后看不出来（调用点在函数定义处）。
        t0 = time.time()
        try:
            asset, w, h = pages.ensure_page_asset(batch, 1)
            cost = time.time() - t0
            ok_r = cost < 5.0 and w > 0 and h > 0
            detail = f"{cost:.2f}s {w}x{h}"
        except Exception as exc:  # noqa: BLE001
            ok_r = False
            detail = f"{type(exc).__name__}: {exc}"
        check("D15 页图渲染不再现转 Word（渲染件已在切题前落库）",
              ok_r, detail)

        transaction.set_rollback(True)


def main() -> int:
    print("=" * 64)
    print("Word 试卷配图与裁题页验收 · 转换 / 抽取 / 页表 / 归属 / 前端")
    print("=" * 64)
    docx_bytes = build_docx()
    _pdf, ok_backend = part_convert(docx_bytes)
    part_extract(docx_bytes, ok_backend)
    part_no_silent_fallback(docx_bytes)
    part_contract()
    part_end_to_end(docx_bytes, ok_backend)
    print("=" * 64)
    ok = sum(1 for _n, o, _d in _results if o)
    bad = len(_results) - ok
    print(f"PASS {ok} / FAIL {bad}")
    for n, o, d in _results:
        if not o:
            print(f"  ✗ {n}  → {d}")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
