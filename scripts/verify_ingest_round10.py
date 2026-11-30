"""第十轮验收：配图坐标 / 共用 / 按类别框选 / 公式增强。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 ZF_CACHE=locmem \
      <python> scripts/verify_ingest_round10.py

分组：
  F  公式增强（纯函数，无 IO）—— 含「数字不许变」的反向断言
  C  分割块的页内坐标（`_piece_page_rect` / `_figure_coords`）
  S  共用（`share_figure`，**事务内自建两条题 + 必回滚**）
  P  图注区间（`_looks_like_caption` / `_shared_span_items`）
  R  前端静态判据（结构锚点，不锚中文短语 —— 见 V-115）

★ 本脚本**不碰活数据的语义**：S 组自建题、跑完 `set_rollback`；
  存储文件数前后一致（V-116：`crop_figure` 先落文件再落行）。
"""

from __future__ import annotations

import io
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

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"OK   {name}" + (f"  → {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"FAIL {name}" + (f"  → {detail}" if detail else ""))


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════
#  F · 公式增强
# ══════════════════════════════════════════════════════════════
def part_formula() -> None:
    from apps.ingest import formula

    cases = [
        # (原文, 期望, 说明)
        ("F=3n-2PL-PH", "F=3n-2PL-PH", "干净公式不动"),
        ("a<=b", "a≤b", "<= → ≤"),
        ("x>=0.5", "x≥0.5", ">= → ≥"),
        ("a!=b", "a≠b", "!= → ≠"),
        ("40+-0.05", "40±0.05", "+- → ±"),
        ("3x5=15", "3×5=15", "数字之间的 x → ×"),
        ("Φ40H7", "φ40H7", "Φ → φ"),
        ("σ＝＋5", "σ=+5", "全角等号/加号"),
        ("（1）0.05mm", "(1)0.05mm", "全角括号"),
        ("温度 20℃", "温度 20℃", "不留改（℃ 是正常写法）"),
    ]
    for raw, want, note in cases:
        got, _fixes, _rej = formula.normalize(raw)
        check(f"F 公式 {note}", got == want, f"{raw!r} → {got!r}（期望 {want!r}）")

    # ★★ 反向断言：数字序列**不许变**。写成「改完还相同」的等式，
    #   而不是「某个字没出现」——后者对新增规则不设防。
    tricky = ["M20O", "φ40", "1O0", "P_L=0.5", "10x20"]
    bad = []
    for t in tricky:
        out, _f, _r = formula.normalize(t)
        if formula.digits_of(out) != formula.digits_of(t):
            bad.append((t, out))
    check("F 数字序列零改动（5 条含歧义样本）", not bad, str(bad))

    # 有歧义只标记，不改
    out, fixes, _ = formula.normalize("M20O")
    check("F 字母 O 不被改成 0（只标记）",
          out == "M20O" and not fixes, f"{out!r} fixes={fixes}")
    marks = formula.suspects("M20O")
    check("F 字母 O 出现在数字之间 → 报 FORMULA_O_AS_ZERO",
          any(m["code"] == "FORMULA_O_AS_ZERO" for m in marks),
          str([m["code"] for m in marks]))
    marks2 = formula.suspects("长度 50mm2")
    check("F 单位上标 → 报 FORMULA_UNIT_POWER",
          any(m["code"] == "FORMULA_UNIT_POWER" for m in marks2),
          str([m["code"] for m in marks2]))
    check("F 干净公式不产生可疑项",
          formula.suspects("F=3n-2PL-PH") == [],
          str(formula.suspects("F=3n-2PL-PH")))

    fields, fx, mk = formula.enhance_fields({
        "stem_text": "取 a<=b 且 Φ20", "answer": "", "opt_A": "3x5=15",
    })
    check("F 空字段原样返回、不新增键",
          fields["answer"] == "" and set(fields) == {"stem_text", "answer", "opt_A"},
          str(sorted(fields)))
    check("F 逐字段记录改动",
          any(f["field"] == "stem_text" for f in fx)
          and any(f["field"] == "opt_A" for f in fx),
          str(fx))

    # ── 接线：导入链路与重切预览都必须调用它（否则模块是死代码）──
    #
    # ★★ 2026-11-10 改锚点：调用点新增了 `lexicon=` 参数（L0 矢量层），
    #    原来锚的是完整字面量 `_enhance_formulas(raw_items)`，签名一变就
    #    `ValueError: substring not found` —— 整个脚本崩掉，**79 条判据一条
    #    都没跑**。锚点改成前缀（容忍关键字参数），并补一条更强的：
    #    「结构词典真的随调用传下去了」。
    pipe = read("server/apps/ingest/pipeline.py")
    call = "_enhance_formulas(raw_items"
    check("F 导入链路调用 `_enhance_formulas(raw_items, ...)`",
          call in pipe, "")
    check("F 增强发生在 `_seg_snapshot` 之前（快照记的是老师看到的文本）",
          pipe.index(call)
          < pipe.index("_seg_snapshot(raw_items[i - 1])"), "")
    check("F ★ 结构词典（L0）随调用传进去（不传 = 矢量层写了也不生效）",
          'lexicon=meta.get("formula_lexicon")' in pipe, "")
    resg = read("server/apps/ingest/resegment.py")
    check("F 重切预览也做增强（预览与导入同一套文本）",
          "_enhance_formulas(result)" in resg and resg.count("_enhance_formulas(result)") >= 3,
          f"调用 {resg.count('_enhance_formulas(result)')} 处")
    warn = read("web/src/constants/ingestWarnings.ts")
    check("F 两条告警码已登记（否则界面显示原始码）",
          "FORMULA_TEXT_FIXED:" in warn and "FORMULA_SUSPECT:" in warn, "")


# ══════════════════════════════════════════════════════════════
#  C · 分割块的页内坐标
# ══════════════════════════════════════════════════════════════
def part_coords() -> None:
    from apps.ingest import pipeline as PL
    from apps.ingest.pages import px_per_pt

    class FakeIm:
        width = 200
        height = 100

    row = {"bbox_px": [100.0, 50.0, 500.0, 250.0]}
    # 源图 200×100 映射到页图 400×200 → 缩放 2 倍
    got = PL._piece_page_rect(row, FakeIm(), [50, 10, 100, 60])
    check("C01 块 → 页图 px（按比例 + 平移）",
          got == [200.0, 70.0, 300.0, 170.0], str(got))

    check("C02 母图没有 bbox_px → 返回 None（不猜）",
          PL._piece_page_rect({}, FakeIm(), [0, 0, 10, 10]) is None, "")
    check("C03 源图尺寸为 0 → 返回 None（不除零）",
          PL._piece_page_rect(row, type("X", (), {"width": 0, "height": 0})(),
                              [0, 0, 10, 10]) is None, "")

    # `_figure_coords`：rect（页图 px）优先，其次 bbox（pt）
    page, bbox, bbox_px = PL._figure_coords({
        "page": 3, "rect": [100, 200, 300, 400]})
    k = px_per_pt()
    check("C04 rect 直接成为 bbox_px",
          bbox_px == [100.0, 200.0, 300.0, 400.0] and page == 3, str(bbox_px))
    check("C05 同时换算出 PDF 点 bbox（差 px_per_pt 倍）",
          bbox is not None and abs(bbox[0] - 100 / k) < 0.02,
          f"bbox={bbox} k={k}")

    page2, bbox2, px2 = PL._figure_coords({"page": 2, "bbox": [72, 72, 144, 144]})
    check("C06 只有 bbox（老调用方）→ 反算 bbox_px",
          px2 is not None and abs(px2[0] - 72 * k) < 0.02, str(px2))

    page3, bbox3, px3 = PL._figure_coords({"page": 1})
    check("C07 两个都没有 → 都为空（诚实为空，不编一个框）",
          bbox3 is None and px3 is None, f"{bbox3} / {px3}")

    # 挂图落库必须写 bbox_px（并且是在 stale 清理**之后**写回）
    src = read("server/apps/ingest/pipeline.py")
    _i0 = src.index("def attach_figures(")
    _i1 = src.index("\ndef ", _i0 + 5)
    seg = src[_i0:_i1]
    check("C08 attach_figures 落 bbox_px（调整才能预填）",
          "row.update(_coord_fields(src))" in seg, "")
    check("C09 替换分支在清 stale **之后**才写坐标",
          seg.index('row.pop(stale') < seg.index("row.update(_coord_fields(src))"),
          "顺序反了会让新坐标被清掉")
    check("C10 自动拆分块也带页内坐标（不再是只有 split_rect）",
          '"bbox_px": _piece_page_rect(row, im, b["rect"])' in src, "")

    fe = read("web/src/components/ingest/FigureCropDialog.vue")
    check("C11 前端挂图时提交 page + rect",
          "page: c.page" in fe and "rect: c.rect" in fe, "")
    check("C12 已切开的块不再被重新拆（打开弹窗时自动跑的那次）",
          "splitBefore" in fe, "")
    osd = read("web/src/components/ingest/OptionSplitDialog.vue")
    check("C13 一键分割的块也带 page + rect",
          "page: fig.page" in osd and "rect: it.rect" in osd, "")


# ══════════════════════════════════════════════════════════════
#  A · 挂图落坐标（真跑 `attach_figures`，事务内自建 + 必回滚）
# ══════════════════════════════════════════════════════════════
def part_attach() -> None:
    """第 1 项的**行为**判据（C 组只是换算与源码锚点）。

    ★ 用户原话是「快速分割后的图片素材，点击调整时，会显示这张图没有可用坐标」。
      真因是 `crop_figures_batch` 逐框返回了 `rect`，而 `attach_figures` 只收
      `asset_id` + `attach_point` —— 换算再对，只要没落库，「调整」就永远退回整页。
      所以这里不看代码长什么样，直接挂一次图、再读回来。
    """
    from django.db import transaction

    from apps.ingest import pipeline as PL
    from apps.ingest.models import IngestBatch, IngestItem
    from apps.ingest.pages import px_per_pt
    from apps.media.models import Asset

    batch = (IngestBatch.objects.exclude(status="COMPLETED")
             .filter(items__isnull=False).order_by("-id").first())
    assets = list(Asset.objects.filter(kind="QUESTION_FIGURE")
                  .order_by("-pk")[:2])
    if batch is None or len(assets) < 2:
        for k in ("A01", "A02", "A03", "A04", "A05"):
            check(f"{k} 挂图落坐标", False, "活库里没有可用批次/两张配图资源")
        return

    a1, a2 = assets
    k = px_per_pt()
    rect = [100.0, 200.0, 300.0, 400.0]

    with transaction.atomic():
        item = IngestItem.objects.create(
            org_id=batch.org_id, batch=batch, seq=9101, status="PENDING",
            raw_segment={"stem_text": "挂图坐标自检", "printed_seq": 9101,
                         "figures": []},
        )

        def figs() -> list[dict]:
            item.refresh_from_db()
            return list((item.raw_segment or {}).get("figures") or [])

        # A01/A02：带 page + rect 挂进来（这正是前端提交的形状）
        PL.attach_figures(
            org_id=batch.org_id, user=batch.created_by, item_id=item.pk,
            figures=[{"asset_id": a1.pk, "attach_point": "STEM",
                      "page": 2, "rect": rect}],
        )
        f0 = figs()[0]
        check("A01 挂图时带上 rect → 落库有 bbox_px（调整才不会退回整页）",
              f0.get("bbox_px") == rect, str(f0.get("bbox_px")))
        check("A02 同一张图也换算出了 PDF 点 bbox",
              f0.get("bbox") is not None
              and abs(float(f0["bbox"][0]) - rect[0] / k) < 0.02,
              f"{f0.get('bbox')} k={k}")
        check("A02b 页码跟着落（跨页卷子靠它选对页图）",
              f0.get("page") == 2, str(f0.get("page")))

        # A03：老调用方（只给 asset_id）→ 宁可没坐标，也不编一个框
        PL.attach_figures(
            org_id=batch.org_id, user=batch.created_by, item_id=item.pk,
            figures=[{"asset_id": a2.pk, "attach_point": "OPTION_A"}],
        )
        f1 = [f for f in figs() if int(f.get("asset_id")) == a2.pk][0]
        check("A03 没给坐标就不写 bbox_px（不默认到页首）",
              "bbox_px" not in f1 and "bbox" not in f1, str(f1.get("bbox_px")))

        # A04：替换成**不带坐标**的图 → 旧坐标必须清掉
        #      留着会让裁剪框预填到「上一张图的位置」，界面看不出是旧坐标。
        PL.attach_figures(
            org_id=batch.org_id, user=batch.created_by, item_id=item.pk,
            figures=[{"asset_id": a2.pk, "attach_point": "STEM"}],
            replace_index=0,
        )
        cur = figs()
        check("A04 替换后旧 bbox_px 被清掉（不残留上一张图的位置）",
              len(cur) == 2 and "bbox_px" not in cur[0], str(cur[0].get("bbox_px")))

        # A05：替换成**带坐标**的图 → 新坐标要留下
        #      ★ 这条专治顺序坑：`row.pop(stale)` 在写回之前会把新坐标一起清掉。
        PL.attach_figures(
            org_id=batch.org_id, user=batch.created_by, item_id=item.pk,
            figures=[{"asset_id": a2.pk, "attach_point": "STEM",
                      "page": 3, "rect": [10, 20, 110, 220]}],
            replace_index=0,
        )
        cur = figs()
        check("A05 替换成带坐标的图 → 新坐标写进去了（不是被 stale 清理吃掉）",
              cur[0].get("bbox_px") == [10, 20, 110, 220]
              and cur[0].get("page") == 3, str(cur[0].get("bbox_px")))

        transaction.set_rollback(True)

    check("A06 事务回滚后临时题不留痕",
          not IngestItem.objects.filter(pk=item.pk).exists(), "")


# ══════════════════════════════════════════════════════════════
#  S · 共用（事务内自建 + 必回滚）
# ══════════════════════════════════════════════════════════════
def part_share() -> None:
    from django.db import transaction

    from apps.ingest import pipeline as PL
    from apps.ingest.models import IngestBatch, IngestItem
    from apps.media.models import Asset

    batch = (IngestBatch.objects.exclude(status="COMPLETED")
             .filter(items__isnull=False).order_by("-id").first())
    asset = Asset.objects.filter(kind="QUESTION_FIGURE").order_by("-pk").first()
    if batch is None or asset is None:
        for k in ("S01", "S02", "S03", "S04", "S05"):
            check(f"{k} 共用", False, "活库里没有可用批次/配图资源（无法自建）")
        return

    with transaction.atomic():
        src = IngestItem.objects.create(
            org_id=batch.org_id, batch=batch, seq=9001,
            status="PENDING",
            raw_segment={
                "stem_text": "来源题", "printed_seq": 9001,
                "figures": [{
                    "asset_id": asset.pk, "attach_point": "STEM",
                    "page": 1, "bbox_px": [10, 20, 110, 220],
                    "bbox": [3.6, 7.2, 39.6, 79.2],
                }],
            },
        )
        t1 = IngestItem.objects.create(
            org_id=batch.org_id, batch=batch, seq=9002, status="PENDING",
            raw_segment={"stem_text": "目标一", "printed_seq": 9002},
        )
        t2 = IngestItem.objects.create(
            org_id=batch.org_id, batch=batch, seq=9003, status="PENDING",
            raw_segment={"stem_text": "目标二", "printed_seq": 9003},
        )

        res = PL.share_figure(
            org_id=batch.org_id, user=batch.created_by,
            item_id=src.pk, index=0, targets=[t1.pk, t2.pk],
        )
        check("S01 两条题都挂上了", len(res["shared"]) == 2, str(res["shared"]))
        t1.refresh_from_db()
        t2.refresh_from_db()
        figs1 = (t1.raw_segment or {}).get("figures") or []
        check("S02 目标题有一条、且与来源共用同一个 asset",
              len(figs1) == 1 and int(figs1[0]["asset_id"]) == asset.pk,
              str(figs1))
        check("S03 坐标跟着走（共用图也能「调整」预填）",
              figs1[0].get("bbox_px") == [10, 20, 110, 220],
              str(figs1[0].get("bbox_px")))
        check("S04 标记为共用且记来源",
              figs1[0].get("shared") is True
              and int(figs1[0].get("shared_from")) == src.pk, str(figs1[0]))

        res2 = PL.share_figure(
            org_id=batch.org_id, user=batch.created_by,
            item_id=src.pk, index=0, targets=[t1.pk],
        )
        check("S05 重复共用是幂等的（跳过、不新增一条）",
              not res2["shared"]
              and res2["skipped"][0]["reason"] == PL.SHARE_SKIP_ALREADY,
              str(res2["skipped"]))
        t1.refresh_from_db()
        check("S06 幂等之后目标题仍只有一条",
              len((t1.raw_segment or {}).get("figures") or []) == 1, "")

        src.refresh_from_db()
        check("S07 来源图记下共用清单",
              int(t1.pk) in [int(x) for x in
                             (((src.raw_segment or {}).get("figures") or [{}])[0]
                              .get("shared_item_ids") or [])],
              str(((src.raw_segment or {}).get("figures") or [{}])[0]
                  .get("shared_item_ids")))

        transaction.set_rollback(True)

    check("S08 事务回滚后临时题不留痕",
          not IngestItem.objects.filter(pk__in=[src.pk, t1.pk]).exists(), "")

    urls = read("server/apps/ingest/urls.py")
    check("S09 共用路由已注册",
          "item-figure-share" in urls, "")
    view = read("server/apps/ingest/views.py")
    check("S10 视图逐条返回 skipped（不许只说「部分成功」）",
          'res["skipped"]' in view, "")


# ══════════════════════════════════════════════════════════════
#  P · 图注区间 + 跨题共用
# ══════════════════════════════════════════════════════════════
def part_caption() -> None:
    from apps.ingest.extract import _looks_like_caption
    from apps.ingest.figures import _shared_span_items

    m = _looks_like_caption("第12-15题图")
    check("P01 「第12-15题图」被识别为区间",
          m is not None and m.group(1) == "12" and m.group(2) == "15",
          m.groups() if m else "None")
    m2 = _looks_like_caption("第 6 题图")
    check("P02 单题图注仍按原样识别（末题号为空）",
          m2 is not None and m2.group(1) == "6" and m2.group(2) is None,
          m2.groups() if m2 else "None")
    m3 = _looks_like_caption("图 3-5 题图")
    check("P03 带「图」前缀 + 空格的区间",
          m3 is not None and (m3.group(1), m3.group(2)) == ("3", "5"),
          m3.groups() if m3 else "None")
    m4 = _looks_like_caption("3-5 题图")
    check("P03b 无「第」无「图」前缀、但有尾缀「图」的区间",
          m4 is not None and (m4.group(1), m4.group(2)) == ("3", "5"),
          m4.groups() if m4 else "None")
    check("P03c 既无「图」也无「第」的残行不算图注（防误吃正文）",
          _looks_like_caption("3-5 题") is None
          and _looks_like_caption("12题") is None, "")
    check("P04 题干里的「见第12-15题图所示」不算图注（必须整行）",
          _looks_like_caption("见第12-15题图所示") is None, "")

    def it(idx: int, seq: int, page: int, y: float) -> dict:
        return {"index": idx, "printed_seq": seq, "page": page,
                "y0": y, "y1": y + 40, "options": []}

    items = [it(0, 11, 1, 100), it(1, 12, 1, 200), it(2, 13, 1, 300),
             it(3, 14, 1, 400), it(4, 15, 2, 100), it(5, 16, 2, 200)]
    cap = {"page": 1, "seq": 12, "seq_end": 15, "bbox": [0, 210, 40, 220],
           "text": "第12-15题图"}
    span = _shared_span_items(cap, items)
    check("P05 区间取到 12–15 四道题（跨页也认）",
          [x["index"] for x in span] == [1, 2, 3, 4],
          str([x["index"] for x in span]))

    cap_bad = {"page": 1, "seq": 1, "seq_end": 99, "bbox": [0, 210, 40, 220],
               "text": "第1-99题图"}
    check("P06 区间过大（解析错误）→ 不展开（宁可不挂）",
          _shared_span_items(cap_bad, items) == [], "")

    cap_one = {"page": 1, "seq": 12, "seq_end": 12, "bbox": [0, 210, 40, 220],
               "text": "第12题图"}
    check("P07 单题图注不走共用分支",
          _shared_span_items(cap_one, items) == [], "")

    figs = read("server/apps/ingest/figures.py")
    check("P08 bind_figures 收尾标记 shared_items",
          '"shared_items"] = _idxs' in figs, "")
    check("P09 共用图不许挂在选项上（改回 STEM）",
          '_b["attach_point"] = "STEM"' in figs, "")
    pipe = read("server/apps/ingest/pipeline.py")
    check("P10 共用图逐题各落一条（不是共享一行）",
          '"binding_method": "SHARED_CAPTION"' in pipe, "")


# ══════════════════════════════════════════════════════════════
#  R · 前端静态判据（结构锚点）
# ══════════════════════════════════════════════════════════════
def part_front() -> None:
    view = read("web/src/views/ImportView.vue")

    check("R01 判断题：提示行/动作行横跨整行（否则会占掉一个卡片格）",
          ".imp__opt-hint,\n.imp__opt-acts { grid-column: 1 / -1; }" in view, "")

    check("R02 配图动作行有「共用」，且在「调整」之后",
          view.index('@click.stop="openAdjust(figIndex)"')
          < view.index('@click.stop="openShare(figIndex)"'), "")

    check("R03 共用图有标签（几道题各有一份，必须一眼看得出）",
          'v-if="currentFig.shared"' in view, "")

    check("R04 共用后目标题逐个重取（不许前端自己拼一条）",
          "async function onShared(" in view and "I.getBatch(batch.value.id)" in view, "")

    dlg = read("web/src/components/ingest/ShareFigureDialog.vue")
    check("R05 弹窗按 asset 逐题算「已有这张图」",
          "Number(f.asset_id) === Number(assetId.value)" in dlg, "")
    check("R06 已入库/已丢弃的题不可勾选并给出原因",
          "已入库" in dlg and "已丢弃" in dlg, "")
    check("R07 跳过原因走统一映射（不许各写一套文案）",
          "SHARE_SKIP_LABELS" in dlg, "")

    # ★★ 2026-11-06（第十一轮）：素材抽屉已删除，第 1 项后半「点外部收起」
    #   随抽屉一起消失 —— 那个 bug 的成因是「抽屉盖住 62vw，点剩下的空白
    #   什么都不发生」。面板内联进侧栏之后根本不存在「抽屉外面」。
    #   判据**没删**，改守新结构：三件事确实搬进侧栏了，且抽屉真的不在了
    #   （抽屉还在 = 同一功能两处入口）。
    check("R08 素材抽屉已删，添加/删除/挂载改在侧栏内联",
          not (ROOT / "web/src/components/ingest/FigureManagerDrawer.vue")
          .exists()
          and "function openAdd(" in view
          and "async function onDeleteFigure(" in view
          and "async function onSetAttach(" in view, "")

    rsg = read("web/src/components/ingest/ResegmentDialog.vue")
    for k in ("STEM", "OPTIONS", "STEM_FIGURE", "OPTION_GROUP"):
        check(f"R09 按类别框选含 {k}", f"'{k}'" in rsg, "")
    check("R10 按类别模式下每次拖框是**新增**区域",
          "if (mode.value === 'region') {\n    addRegion(r)" in rsg, "")
    check("R11 采纳按类别时只写框过的字段（不覆盖未框的）",
          "const patch: I.ItemPatch = {}" in view, "")
    check("R12 只框了图片也能采纳（旧判据「没有题干就拒绝」已放宽）",
          "hasFigures" in view, "")
    check("R13 后端 resegment 也做公式增强（预览与导入同一套）",
          "_enhance_formulas(result)" in read("server/apps/ingest/resegment.py"), "")


def main() -> int:
    part_formula()
    part_coords()
    part_attach()
    part_share()
    part_caption()
    part_front()
    print("-" * 60)
    print(f"PASS {PASS} / FAIL {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
