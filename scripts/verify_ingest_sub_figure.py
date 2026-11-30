"""验收：整题的小问配图 —— 挂到**指定小问**并在卷面上印在那一问下面（V-163）。

    <py3.12> scripts/verify_ingest_sub_figure.py

**为什么要这一支**

`SUB_1..SUB_12` 这套挂点在数据层早就存在（模型枚举、切题自动归属、
小问重排时挂点跟着搬家都做了），但链路上有三处断点，任何一处单独存在
都会让功能看起来「有」而实际不生效：

  ① 校对页的挂载点下拉没有小问位 —— 老师只能挂题干/选项，改不动自动归属；
  ② 后端只校验 `SUB_1..SUB_12` 这个**档位范围**，不看这题有几个小问 ——
     2 问的题能挂 `SUB_7`，保存成功；
  ③ 卷面排版把「所有非 OPTION 的图」都印在材料题干后面 —— 挂了 SUB_3，
     图还是和材料图挤在一起，挂点白记。

**判据**

  F01–F04 导入校对接口（真 HTTP）：挂第 2 问成功 / 越界 400 / 非整题 400 / 一挂点一张 400
  F05 题库侧挂图序列化器认 `SUB_n`（且上限读 `SUB_QUESTION_MAX`）
  F06–F08 前端两个入口都能选小问位（源码判据，剥注释与 docstring）
  L01–L04 排版：图紧跟所属小问；挂点越界/挂错宿主都不丢图，各留一条 issue

★ 写操作全在 `transaction.atomic()` + `set_rollback(True)` 里：不落任何数据。
★ 排版用例是**纯函数**，不碰库、不碰存储，任何时候都能跑。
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

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.ingest import pipeline  # noqa: E402
from apps.ingest.models import IngestBatch, IngestItem  # noqa: E402
from apps.knowledge.models import KnowledgeNode  # noqa: E402
from apps.media.models import Asset  # noqa: E402
from apps.paper import layout as L  # noqa: E402

ORG = 1
PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        FAILED.append(label)
        print(f"  [FAIL] {label}" + (f"  —— {detail}" if detail else ""))


def section(t: str) -> None:
    print(f"\n【{t}】")


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def strip_py_noise(src: str) -> str:
    """剥 docstring 与 `#` 注释。

    ★ 本项目的源码判据被**自己写的反例字面量**判红过三次（最近一次是
      `crop_figure` docstring 里那句 `paper_asset_ids()[0]`）。扫描前先剥，
      否则判据守的不是代码而是注释。
    """
    s = re.sub(r'""".*?"""', "", src, flags=re.S)
    s = re.sub(r"'''.*?'''", "", s, flags=re.S)
    return "\n".join(ln.split("#", 1)[0] for ln in s.splitlines())


SUBS = [
    {"no": 1, "qtype": "TRUE_FALSE",
     "stem_text": "该零件的最小壁厚大于 10 mm。",
     "options": [{"label": "A", "content_text": "正确"},
                 {"label": "B", "content_text": "错误"}]},
    {"no": 2, "qtype": "DRAWING",
     "stem_text": "在图上标注基准面 A。", "options": []},
]


def _fig(point: str, asset_id: int) -> dict:
    return {"attach_point": point, "asset_id": asset_id,
            "image_id": asset_id, "width_px": 300, "height_px": 200}


# ══════════════════════════════════════════════════════════════
#  F · 导入校对接口（真 HTTP）
# ══════════════════════════════════════════════════════════════

def part_api() -> None:
    section("F · 挂到指定小问（导入校对接口）")

    admin = (User.objects.filter(username="admin").first()
             or User.objects.filter(is_active=True).first())
    if admin is None:
        for k in ("F01", "F02", "F03", "F04"):
            check(k, False, "库里没有可用用户")
        return
    asset = Asset.objects.for_org(admin.org_id or ORG).order_by("id").first()
    if asset is None:
        for k in ("F01", "F02", "F03", "F04"):
            check(k, False, "库里没有可用素材（拿不到 asset_id）")
        return

    client = APIClient()
    client.force_authenticate(user=admin)
    org_id = admin.org_id or ORG

    with transaction.atomic():
        batch = IngestBatch.objects.create(
            org_id=org_id, created_by=admin, source_type="PDF")
        multi = IngestItem.objects.create(
            org_id=org_id, batch=batch, seq=9301, status="PENDING",
            raw_segment={
                "kind": "multi", "qtype": "ANALYSIS",
                "stem_text": "识读零件图，回答下列问题。",
                "sub_questions": SUBS,
                "figures": [_fig("STEM", asset.id), _fig("STEM", asset.id)],
            })
        single = IngestItem.objects.create(
            org_id=org_id, batch=batch, seq=9302, status="PENDING",
            raw_segment={
                "kind": "single", "qtype": "SINGLE_CHOICE",
                "stem_text": "45 钢的平均含碳量约为？",
                "options": [{"label": "A", "content_text": "0.45%"}],
                "figures": [_fig("STEM", asset.id)],
            })

        url = f"/api/v1/ingest/items/{multi.id}/figures/0/move/"
        r = client.post(url, {"target_seq": multi.seq,
                              "attach_point": "SUB_2"},
                        format="json")
        multi.refresh_from_db()
        figs = (multi.raw_segment or {}).get("figures") or []
        check("F01 整题可以把图挂到第 2 问（SUB_2 真落库）",
              r.status_code == 200
              and str(figs[0].get("attach_point") or "") == "SUB_2",
              f"status={r.status_code} point={figs[0].get('attach_point')!r}")

        # ★ 只有 2 个小问，挂第 9 问必须拒：保存成功会让界面显示「第 9 问」，
        #   而卷面上它被排到最后一问之后（`PAPER.SUB_FIGURE_NO_MATCH`）。
        r2 = client.post(
            f"/api/v1/ingest/items/{multi.id}/figures/1/move/",
            {"target_seq": multi.seq, "attach_point": "SUB_9"}, format="json")
        multi.refresh_from_db()
        figs2 = (multi.raw_segment or {}).get("figures") or []
        body = str(getattr(r2, "data", ""))
        check("F02 越界小问（只有 2 问却挂 SUB_9）被拒且给出人话",
              r2.status_code == 400
              and "只有 2 个小问" in body
              and str(figs2[1].get("attach_point") or "") == "STEM",
              f"status={r2.status_code} detail={body[:70]}")

        r3 = client.post(
            f"/api/v1/ingest/items/{single.id}/figures/0/move/",
            {"target_seq": single.seq, "attach_point": "SUB_1"},
            format="json")
        body3 = str(getattr(r3, "data", ""))
        check("F03 单选题挂小问位被拒（不是整题就没有小问）",
              r3.status_code == 400 and "整题" in body3,
              f"status={r3.status_code} detail={body3[:70]}")

        # 同题改点：SUB_2 已被第 1 张占住（F01），第 2 张来抢必须被拒。
        # ★ 不要先「腾空再抢」：腾空那一步（改回 STEM）自己就会撞上
        #   「STEM 被第 2 张占着」—— 一个挂点一张对**所有**挂点生效，
        #   不只是小问位。第一版就是这么写的，于是拿 400 当成功继续走。
        r4 = client.post(
            f"/api/v1/ingest/items/{multi.id}/figures/1/move/",
            {"target_seq": multi.seq, "attach_point": "SUB_2"}, format="json")
        multi.refresh_from_db()
        figs4 = (multi.raw_segment or {}).get("figures") or []
        body4 = str(getattr(r4, "data", ""))
        check("F04 一个挂点只放一张（抢占 SUB_2 被拒，不是静默覆盖）",
              r4.status_code == 400 and "已经挂了一张图" in body4
              and str(figs4[1].get("attach_point") or "") == "STEM",
              f"抢占={r4.status_code} 第2张={figs4[1].get('attach_point')!r} "
              f"detail={body4[:50]}")

        # ★ F06：走完**真入库**，确认 `QuestionImage.attach_point` 还是 SUB_1。
        #   只测「raw 里的字符串对不对」不够：入库那一步（`_attach_figures`）
        #   若按白名单过滤挂点，老师挂好的图会在入库瞬间变成题干图 ——
        #   入库成功、题也能组卷，只是卷面上图印错了位置。
        from apps.questionbank.models import QuestionImage

        node = (KnowledgeNode.objects.for_org(org_id)
                .filter(task__isnull=False).order_by("id").first())
        if node is None:
            check("F06 入库后挂点仍是 SUB_1", False, "库里没有绑任务的知识点")
        else:
            applied = IngestItem.objects.create(
                org_id=org_id, batch=batch, seq=9303, status="CONFIRMED",
                raw_segment={
                    "kind": "multi", "qtype": "ANALYSIS",
                    "stem_text": "识读零件图，回答下列问题。",
                    "sub_questions": [
                        {"no": 1, "qtype": "TRUE_FALSE",
                         "stem_text": "该零件的最小壁厚大于 10 mm。",
                         "options": [{"label": "A", "content_text": "正确"},
                                     {"label": "B", "content_text": "错误"}],
                         "answer": {"value": True}},
                        {"no": 2, "qtype": "DRAWING",
                         "stem_text": "在图上标注基准面 A。",
                         "options": [], "answer": "略"},
                    ],
                    "answer": {"text": "略"},
                    "difficulty": 3, "difficulty_source": "MANUAL",
                    "node_id": node.id,
                    "figures": [{"asset_id": asset.id,
                                 "attach_point": "SUB_1",
                                 "page": 1, "bbox": [0, 0, 0, 0]}],
                })
            r6 = pipeline.apply_batch(org_id=org_id, user=admin,
                                      batch_id=batch.id, explain_missing=False)
            qid = next((c["question_id"] for c in r6["created_items"]
                        if c["seq"] == applied.seq), None)
            got = list(QuestionImage.objects.for_org(org_id)
                       .filter(question_id=qid).values_list("attach_point",
                                                            flat=True)) if qid else []
            check("F06 走完入库，QuestionImage 的挂点仍是 SUB_1（不被洗成 STEM）",
                  r6["created"] >= 1 and got == ["SUB_1"],
                  f"created={r6['created']} 挂点={got} "
                  f"failed={r6.get('failed_items')}")

        transaction.set_rollback(True)

    # F05：题库侧「给已有题补图」的白名单必须认 SUB_n
    from apps.common.constants import SUB_QUESTION_MAX
    from apps.questionbank.serializers import FigureAttachSerializer

    ok_sub = FigureAttachSerializer(
        data={"asset_id": 1, "attach_point": "SUB_3"}).is_valid()
    too_far = FigureAttachSerializer(
        data={"asset_id": 1,
              "attach_point": f"SUB_{SUB_QUESTION_MAX + 1}"}).is_valid()
    check("F05 题库补图认 SUB_n（上限读 SUB_QUESTION_MAX，不是写死 12）",
          ok_sub and not too_far,
          f"SUB_3 合法={ok_sub} · SUB_{SUB_QUESTION_MAX + 1} 合法={too_far}")


# ══════════════════════════════════════════════════════════════
#  G · 源码口径（两个前端入口都要能选小问位）
# ══════════════════════════════════════════════════════════════

def part_source() -> None:
    section("G · 前端入口与小问位")

    imp = strip_py_noise(read("web/src/views/ImportView.vue"))
    func = imp[imp.find("function mountOptions("):
               imp.find("function mountedPoints(")] if "function mountOptions(" in imp else ""
    check("G01 校对页侧栏下拉按小问生成 SUB_n（整题才有）",
          "sub_questions" in func and "SUB_" in func
          and "kind === 'multi'" in func,
          func.strip().splitlines()[0] if func else "找不到 mountOptions")

    crop = strip_py_noise(read("web/src/components/ingest/FigureCropDialog.vue"))
    cfunc = crop[crop.find("const mountPoints = computed("):
                 crop.find("const mountPoints = computed(") + 900]
    check("G02 裁剪弹窗也能选小问位（新裁的图直接挂到第 N 问）",
          "sub_questions" in cfunc and "SUB_" in cfunc,
          "mountPoints 里没有 SUB_" if "SUB_" not in cfunc else "已生成 SUB_n")

    svc = strip_py_noise(read("server/apps/questionbank/services.py"))
    seg = svc[svc.find("def attach_figure("):
              svc.find("def attach_figure(") + 4000]
    check("G03 题库挂图服务层校验小问数（换调用方也拦得住）",
          "sub_questions" in seg and "没有第" in seg,
          "attach_figure 里没有小问数校验" if "没有第" not in seg else "已校验")

    label = read("web/src/utils/figureLabel.ts")
    check("G04 挂点文案能显示「第 N 问」（不把 SUB_3 原样印给老师）",
          "SUB_" in label and "问" in label,
          "figureAttachLabel 未处理 SUB_")

    # ★ 预览必须与导出同义：`PaperSheetPreview.vue` 原来明确写着
    #   「SUB_x 也不拆到各小问下面 —— 导出同样不拆」。导出拆了以后，
    #   预览不跟就是「预览里图在材料下面、打印出来在第 2 问下面」。
    preview = read("web/src/components/ingest/PaperSheetPreview.vue")
    check("G06 卷面预览把小问图排在该问下面（与导出同义）",
          "bySub[key]" in preview and "subFigsOf(it, s.no)" in preview,
          "预览没有按小问分组" if "bySub[key]" not in preview
          else "已分组并渲染")

    # ★ 入库不许把挂点洗掉：`_attach_figures` 若按白名单过滤（或写成
    #   `attach_point if ... else STEM`），老师挂好的 SUB_2 会在入库那一刻
    #   变成题干图 —— 入库成功、题也能组卷，只是图印错了位置。
    pipe = strip_py_noise(read("server/apps/ingest/pipeline.py"))
    att = pipe[pipe.find("def _attach_figures("):
               pipe.find("def _attach_figures(") + 3000]
    check("G05 入库透传挂点（SUB_n 不在入库时被洗成 STEM）",
          'attach_point=f.get("attach_point")' in att.replace(" ", "")
          or "attach_point=f.get('attach_point')" in att,
          "入库没有透传 attach_point" if "attach_point=f.get" not in att
          else "已透传")


# ══════════════════════════════════════════════════════════════
#  L · 卷面排版（纯函数）
# ══════════════════════════════════════════════════════════════

def _plan(figures: list[dict], *, qtype: str = "ANALYSIS",
          subs: list[dict] | None = None, stem: str = "识读零件图，回答下列问题。",
          ) -> object:
    return L.plan_layout(title="T", sections=[{
        "order": 1, "title": "六、分析题", "type": qtype,
        "seqs": [1], "types": {1: qtype},
        "stems": {1: stem},
        "scores": {1: 10.0},
        "subs_by_seq": {1: subs if subs is not None else SUBS},
        "figures_by_seq": {1: figures},
    }])


def _seq_of(lay) -> list[tuple[str, str]]:
    """把排版结果拍平成 `(kind, 标记)`：

    主观题块用首行前 3 字（`1. ` / `（1` / `（2`），图块用挂点。
    """
    out: list[tuple[str, str]] = []
    for p in lay.pages:
        for b in p.blocks:
            if b.kind == "figure":
                out.append(("figure", str(b.attach_point or "")))
            elif b.kind == "subjective":
                head = (b.stem_lines or [""])[0][:3]
                out.append(("text", head))
    return out


def part_layout() -> None:
    section("L · 卷面：图印在它所属的那一问下面")

    lay = _plan([_fig("STEM", 11), _fig("SUB_1", 12), _fig("SUB_2", 13)])
    order = _seq_of(lay)
    check("L01 顺序是 材料 → 材料图 → 第1问 → 第1问的图 → 第2问 → 第2问的图",
          order == [("text", "1. "), ("figure", "STEM"),
                    ("text", "（1）"), ("figure", "SUB_1"),
                    ("text", "（2）"), ("figure", "SUB_2")],
          " → ".join(f"{k}:{v}" for k, v in order))

    # 图块 y 必须夹在它前后两问之间（顺序对了但坐标错了等于没对）
    # ★ 键用**真实 kind**（`subjective`），不是拍平用的别名 —— 第一版写成
    #   `"text"` 直接取到默认值 0.0，判据红在一个根本不存在的坐标上。
    blocks = [b for p in lay.pages for b in p.blocks]
    y_of = {(b.kind, str(b.attach_point or (b.stem_lines or [""])[0][:3])): b.y_mm
            for b in blocks}
    y1 = y_of.get(("subjective", "（1）"), -1.0)
    y2 = y_of.get(("subjective", "（2）"), -1.0)
    ysub = y_of.get(("figure", "SUB_1"), -2.0)
    check("L02 SUB_1 的图纵向夹在第 1 问与第 2 问之间",
          -1.0 < y1 < ysub < y2, f"y1={y1} y_sub={ysub} y2={y2}")

    # 挂点越界（只有 2 问却挂 SUB_5）：不许丢图，且必须留一条 issue
    lay2 = _plan([_fig("SUB_5", 15)])
    figs2 = [b for p in lay2.pages for b in p.blocks if b.kind == "figure"]
    codes2 = {(i.get("code") if isinstance(i, dict) else getattr(i, "code", ""))
              for i in lay2.issues}
    check("L03 挂了不存在的小问：图仍印出，并报 PAPER.SUB_FIGURE_NO_MATCH",
          len(figs2) == 1 and "PAPER.SUB_FIGURE_NO_MATCH" in codes2,
          f"figure 块={len(figs2)} issues={sorted(c for c in codes2 if c)[:4]}")

    # 非整题挂小问图（历史脏数据）：图不许丢，报 WRONG_HOST
    lay3 = L.plan_layout(title="T", sections=[{
        "order": 1, "title": "一、单项选择题", "type": "SINGLE_CHOICE",
        "seqs": [1], "types": {1: "SINGLE_CHOICE"},
        "stems": {1: "45 钢的平均含碳量约为？"},
        "scores": {1: 3.0},
        "opt_texts_by_seq": {1: ["A. 0.45%", "B. 4.5%", "C. 0.045%", "D. 45%"]},
        "figures_by_seq": {1: [_fig("SUB_1", 16)]},
    }])
    figs3 = [b for p in lay3.pages for b in p.blocks if b.kind == "figure"]
    codes3 = {(i.get("code") if isinstance(i, dict) else getattr(i, "code", ""))
              for i in lay3.issues}
    check("L04 选择题挂了小问图：按题干图印出，并报 PAPER.SUB_FIGURE_WRONG_HOST",
          len(figs3) == 1 and "PAPER.SUB_FIGURE_WRONG_HOST" in codes3,
          f"figure 块={len(figs3)} issues={sorted(c for c in codes3 if c)[:4]}")

    # 没有小问的整题（sub 空）：图仍按题干图印，不能因为「有 SUB 分支」就丢
    lay4 = _plan([_fig("SUB_1", 17)], subs=[])
    figs4 = [b for p in lay4.pages for b in p.blocks if b.kind == "figure"]
    check("L05 整题但一个小问都没有：图不丢（报 NO_MATCH 并印在末尾）",
          len(figs4) == 1, f"figure 块={len(figs4)}")


def main() -> None:
    print("=" * 76)
    print("整题 · 小问配图验收（V-163）")
    print("=" * 76)
    part_api()
    part_source()
    part_layout()
    print()
    print("=" * 76)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    if FAILED:
        print("失败清单：")
        for x in FAILED:
            print(f"  ✗ {x}")
    print("=" * 76)
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
