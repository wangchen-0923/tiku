# -*- coding: utf-8 -*-
"""第十一轮验收 —— 配图区搬入侧栏 / 机械制图符号 / 列表预览渲染公式。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 ZF_CACHE=locmem \\
      <py312> scripts/verify_ingest_round11.py

三件事，判据各守一头：

  A · **配图与素材区**（用户原话：「将素材管理页中的添加、删除、挂载都移到
      核对页的配图与素材区，重新布局该区域的所有功能按钮。删除素材管理页的
      相关功能」）
      → 结构判据：抽屉组件不在了、三件事都在侧栏；
      → **行为判据**：真跑 `attach_figures` + `move_figure` + `remove_figure`。
        这三条是老师点下去真的会走的路径，光看源码看不出「同题改挂载点
        到底通不通」—— 第十轮之前它是一刀切 400。

  B · **机械制图符号**（「尺寸标注中的公差、上下偏差，直径 φ」）
      → 不判「有没有那一行字」，而判**每个 label 与 snippet 真的能被 KaTeX
        渲染**：用 Node 直接 import 真源码 `utils/math.ts` 跑 `validateTex`。
        字符串断言在这里毫无意义 —— 插入一个 KaTeX 不认识的命令，
        老师看到的是红字 `\varnothing` 原文。

  C · **列表预览渲染公式**（「输入数学公式符号，左侧的题目预览中显示的还是
      公式代码」）
      → 真跑 `truncateMath` / `renderMathText`：截断不能切断公式
        （`$\\frac{1` 会让整段退化成字面文本，看着像「公式功能坏了」）。

★ 活库只**读**（挑一个批次与两张配图资源）；所有写入都在
  `transaction.atomic()` + `set_rollback(True)` 里，跑完不留痕。
"""

from __future__ import annotations

import json
import os
import subprocess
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
#  A · 配图与素材区（结构 + 真跑后端）
# ══════════════════════════════════════════════════════════════
def part_panel() -> None:
    view = read("web/src/views/ImportView.vue")
    drawer = ROOT / "web/src/components/ingest/FigureManagerDrawer.vue"

    check("A01 素材管理抽屉组件已删除",
          not drawer.exists(),
          "抽屉还在 = 同一件事两处入口，老师不知道以哪处为准")
    check("A02 页面不再引用抽屉（组件标签 / 打开函数都没了）",
          "<FigureManagerDrawer" not in view
          and "openManager(" not in view
          and "managerOpen" not in view,
          "注释里提到历史变量名不算，这里判的是**代码**")

    # ── 三件事都在侧栏 ──
    check("A03 「添加」接在侧栏面板头上（`openAdd`）",
          '@click="openAdd"' in view, "")
    check("A04 「挂到」下拉接在配图卡上（`onSetAttach` + `mountOptions`）",
          "onSetAttach(" in view and "mountOptions(detailItem)" in view, "")
    check("A05 「删除」接在动作行（`onDeleteFigure`，danger 样式）",
          "onDeleteFigure(detailItem, figIndex)" in view
          and 'type="danger" plain' in view, "")

    # ── 已入库的题一个都不给（后端对已入库题 409）──
    # 挂载行、动作行、添加按钮、撤销拆分四处都要挡。
    check("A06 已入库的题不给改配图（四处都挡 `question_id`）",
          view.count('v-if="!detailItem.question_id"') >= 3,
          f"只挡了 {view.count('v-if=\"!detailItem.question_id\"')} 处")

    # ── 删除必须二次确认 ──
    i0 = view.index("async function onDeleteFigure(")
    i1 = view.index("\n}\n", i0)
    seg = view[i0:i1]
    check("A07 删除前二次确认（侧栏里它离「共用」只有 4px）",
          "ElMessageBox.confirm(" in seg and "删除这张素材" in seg, "")

    # ── 撤销自动拆分不能丢 ──
    check("A08 撤销自动拆分仍在（整组操作，`onUndoSplit`）",
          "async function onUndoSplit(" in view
          and "detailAutoSplits" in view, "抽屉删了，这个能力不能跟着消失")
    acts_start = view.index('class="imp__figacts"')
    acts_end = view.index("</div>", view.index("onDeleteFigure(detailItem", acts_start))
    check("A08b 撤销不在动作行里（它是整组操作，不是这张图的动作）",
          "onUndoSplit" not in view[acts_start:acts_end], "")


def part_panel_behaviour() -> None:
    """真跑：挂两张 → 同题换挂载点 → 换到已占用的位置 → 删一张。

    ★ 为什么这条比 A03–A08 重要：前端把下拉接好只证明「按钮在」。
      真正会坏的是后端 —— 第十轮之前 `move_figure` 对「同题」是一刀切
      `raise 目标题目与当前题目相同`，于是挂载点下拉**点了就 400**，
      而界面上只说「改归属失败」。这次把三件事搬进侧栏，走的就是这条路。
    """
    from django.db import transaction

    from apps.ingest import pipeline as PL
    from apps.ingest.models import IngestBatch, IngestItem
    from apps.media.models import Asset

    batch = (IngestBatch.objects.exclude(status="COMPLETED")
             .filter(items__isnull=False).order_by("-id").first())
    assets = list(Asset.objects.filter(kind="QUESTION_FIGURE")
                  .order_by("-pk")[:2])
    if batch is None or len(assets) < 2:
        for k in ("A09", "A10", "A11", "A12", "A13"):
            check(f"{k} 配图动作", False, "活库里没有可用批次/两张配图资源")
        return

    a1, a2 = assets
    with transaction.atomic():
        item = IngestItem.objects.create(
            org_id=batch.org_id, batch=batch, seq=9201, status="PENDING",
            raw_segment={"stem_text": "配图动作自检", "printed_seq": 9201,
                         "figures": []},
        )
        PL.attach_figures(
            org_id=batch.org_id, user=batch.created_by, item_id=item.pk,
            figures=[
                {"asset_id": a1.pk, "attach_point": "STEM"},
                {"asset_id": a2.pk, "attach_point": "OPTION_A"},
            ],
        )

        def figs() -> list[dict]:
            item.refresh_from_db()
            return list((item.raw_segment or {}).get("figures") or [])

        check("A09 两张图各就各位", [f.get("attach_point") for f in figs()]
              == ["STEM", "OPTION_A"], str([f.get("attach_point") for f in figs()]))

        # ── 同题换挂载点（侧栏下拉走的就是这条）──
        res = PL.move_figure(
            org_id=batch.org_id, user=batch.created_by, item_id=item.pk,
            index=0, target_seq=item.seq, attach_point="MATERIAL",
        )
        after = figs()
        check("A10 同题改挂载点生效（不是 400、也不是静默不动）",
              len(after) == 2 and after[0].get("attach_point") == "MATERIAL",
              str([f.get("attach_point") for f in after]))
        check("A10b 改挂载点不动图片本身（asset 不变、数量不变）",
              int(after[0]["asset_id"]) == a1.pk and len(after) == 2, "")
        check("A10c 返回体里带 `source`（前端拿它整题刷新）",
              (res.get("source") or {}).get("id") == item.pk, str(list(res)))

        # ── 换到已被占用的位置：必须报错，不许悄悄覆盖另一张 ──
        blocked = ""
        try:
            PL.move_figure(
                org_id=batch.org_id, user=batch.created_by, item_id=item.pk,
                index=0, target_seq=item.seq, attach_point="OPTION_A",
            )
        except Exception as exc:  # noqa: BLE001
            blocked = str(exc)
        check("A11 换到已占用的挂载点会被拒（不静默覆盖另一张）",
              bool(blocked),
              (blocked.splitlines() or [""])[0][:80] if blocked
              else "没报错 = 两张图挂同一位置，组卷时只有一张生效")
        check("A11b 被拒之后两张图都还在",
              len(figs()) == 2, str(len(figs())))

        # ── 删除 ──
        left_before = Asset.objects.filter(pk=a2.pk).count()
        r = PL.remove_figure(
            org_id=batch.org_id, user=batch.created_by, item_id=item.pk,
            index=1, reason="自检",
        )
        remain = figs()
        check("A12 删除只摘这一条引用（剩 1 张，另一张不动）",
              len(remain) == 1
              and remain[0].get("attach_point") == "MATERIAL"
              and bool(r.get("remaining")), str([f.get("attach_point")
                                                 for f in remain]))
        check("A13 资源不被物理删除（别的题可能还挂着它）",
              left_before == 1
              and Asset.objects.filter(pk=a2.pk).count() == 1, "")

        transaction.set_rollback(True)

    check("A14 事务回滚后临时题不留痕",
          not IngestItem.objects.filter(seq=9201, batch=batch).exists(), "")


# ══════════════════════════════════════════════════════════════
#  B / C · 前端真源码（Node 直接 import .ts）
# ══════════════════════════════════════════════════════════════
NODE_PROBE = r"""
import {
  MATH_SNIPPETS, validateTex, truncateMath, renderMathText,
  scanMath, unclosedMath, containsMath,
} from 'file:///D:/tiku/web/src/utils/math.ts'

const out = { fail: [], notes: {} }

// ── B：机械制图分组 ──
const g = MATH_SNIPPETS.find((s) => s.name === '机械制图')
out.groupNames = MATH_SNIPPETS.map((s) => s.name)
if (!g) {
  out.fail.push('数学工具条里没有「机械制图」分组')
} else {
  out.count = g.items.length
  out.titles = g.items.map((i) => i.title)
  out.snippets = g.items.map((i) => i.snippet)
  for (const it of g.items) {
    // § 是「选中内容/光标」占位符，按「什么都没选中」展开
    const cases = [['label', it.label], ['snippet', it.snippet.replace(/§/g, '')]]
    for (const [tag, tex] of cases) {
      const r = validateTex(tex)
      if (!r.ok) out.fail.push(`${it.title} / ${tag}（${tex}）：${r.message}`)
    }
  }
}

// ── C：列表题干预览 ──
const stem = '已知轴径为 $\\varphi 50^{+0.025}_{0}$ 的配合，求最大间隙并说明理由'
const cut = truncateMath(stem, 12)
out.notes.cut = cut
// ① 截断不能切断公式（半个 `$` 会让整段退化成字面文本）
out.notes.cutUnclosed = unclosedMath(cut)
// ② 截断后的文本里有公式，才该挂渲染组件
out.notes.cutHasMath = containsMath(cut)
// ③ 渲染出口真的出 KaTeX（不是原样印代码）
const html = renderMathText('$\\varphi 50$')
out.notes.rendersKatex = html.includes('class="katex"')
out.notes.noRawDollar = !html.includes('$\\varphi')
// ④ 无公式的纯文本原样保留（不许被转义成乱码）
out.notes.plainOk = renderMathText('普通题干 12 mm').includes('普通题干 12 mm')
// ⑤ 一个公式段被正确识别成 1 段
out.notes.segments = scanMath('$\\varphi 50$').filter((s) => s.type === 'math').length

console.log(JSON.stringify(out))
"""


def run_node() -> dict:
    """写临时探针跑 Node。★ Node 22 能直接 import `.ts`（类型剥离），
    所以跑的是**真源码**，不是复制一份实现来测。"""
    tmp = ROOT / ".cache" / "pw" / "r11_probe.mjs"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(NODE_PROBE, encoding="utf-8")
    try:
        p = subprocess.run(
            ["node", str(tmp)], capture_output=True, text=True,
            cwd=str(ROOT / "web"), timeout=180, check=False,
        )
    finally:
        tmp.unlink(missing_ok=True)
    if p.returncode != 0:
        return {"error": (p.stderr or p.stdout or "").strip()[-600:]}
    line = [ln for ln in p.stdout.splitlines() if ln.strip().startswith("{")]
    if not line:
        return {"error": (p.stdout or "").strip()[-600:]}
    return json.loads(line[-1])


def part_frontend() -> None:
    r = run_node()
    if r.get("error"):
        for k in ("B01", "B02", "B03", "C01", "C02", "C03"):
            check(f"{k} 前端真源码", False, f"Node 跑不起来：{r['error']}")
        return

    # ── B 组 ──
    check("B01 工具条新增「机械制图」分组",
          "机械制图" in (r.get("groupNames") or []), str(r.get("groupNames")))
    check("B02 分组里有 8 条以上（φ/R/SR/公差/螺纹/倒角/粗糙度/μm…）",
          (r.get("count") or 0) >= 8, f"{r.get('count')} 条")

    titles = " ".join(r.get("titles") or [])
    for need, why in [
        ("直径 φ", "用户点名的「直径φ的符号」"),
        ("上/下偏差", "用户点名的「公差、上下偏差」"),
        ("半径 R", "尺寸标注的半径符号"),
        ("球面半径 SR", "球面半径是另一条命令，不能并进 R"),
    ]:
        check(f"B02 {need} 在分组里（{why}）",
              need in titles, titles[:80])

    snips = " ".join(r.get("snippets") or [])
    check("B03 公差用的是「上偏差右上 / 下偏差右下」叠标",
          "^{+§}_{-}" in snips or "^{+}_{-}" in snips.replace("§", ""),
          "写成上下两行 = 不是国标写法")
    check("B03 μm 的单位字母是正体（`\\mathrm{m}`）",
          "\\mu \\mathrm{m}" in snips, "机械制图单位必须正体，斜体 m 是错的")
    check("B04 每条 label / snippet 都能被 KaTeX 渲染（0 条报错）",
          not r.get("fail"), "；".join(r.get("fail") or [])[:400] or "全部通过")

    # ── C 组 ──
    n = r.get("notes") or {}
    check("C01 `truncateMath` 截断后公式定界符仍是配对的",
          n.get("cutUnclosed") == 0, f"cut={n.get('cut')!r}")
    check("C02 截断保留完整公式（不是半截 `$\\frac{1`）",
          n.get("cutHasMath") is True, f"cut={n.get('cut')!r}")
    check("C03 渲染出口出的是 KaTeX，不是原样代码",
          n.get("rendersKatex") is True and n.get("noRawDollar") is True, "")
    check("C04 无公式的纯文本原样保留",
          n.get("plainOk") is True, "")
    check("C05 `$\\varphi 50$` 被识别成 1 个公式段",
          n.get("segments") == 1, str(n.get("segments")))

    view = read("web/src/views/ImportView.vue")
    check("C06 列表预览用 `truncateMath`（不是裸 slice）",
          "return truncateMath(s, 92)" in view
          and "s.slice(0, 92)" not in view, "裸 slice 会落在公式中间")
    check("C07 列表项走 MathText 渲染（含公式才挂，省 KaTeX 开销）",
          "stemHasMath(it)" in view and '<MathText v-if="stemHasMath(it)"' in view,
          "")
    check("C08 判「有没有公式」用的是**截断后**的文本",
          "return containsMath(stemPreview(it))" in view, "")


# ══════════════════════════════════════════════════════════════
#  D · 别把老师指向一个已经不在的入口
# ══════════════════════════════════════════════════════════════
def part_wording() -> None:
    split = read("web/src/components/ingest/OptionSplitDialog.vue")
    check("D01 提示文案不再指向已删的「素材管理 → 调整」",
          "素材管理 → 调整" not in split, "指路要到还在的按钮上")
    check("D02 改指向「这张图上的调整」",
          "这张图上的「调整」" in split, "")


def main() -> int:
    part_panel()
    part_panel_behaviour()
    part_frontend()
    part_wording()
    print("-" * 60)
    print(f"PASS {PASS} / FAIL {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
