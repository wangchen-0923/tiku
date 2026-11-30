"""验收：第九轮 · 配图卡「调整」入口 + 调整页「分割选项」。

    <py3.12> scripts/verify_ingest_adjust_split.py

**这一轮改了什么**
  ① 配图卡的动作行新增「调整」（在「一键分割」之前），进入框选页改框 ——
     一键分割拆得不对时，原来没有任何别的路（根因通常是那张图的框就不准）。
  ② 框选页「裁剪这 N 个框」后面新增「分割选项」：框住**整张**选项图组，
     一步切成 A/B/C/D 进待挂列表，不用「先识别出四个框、再逐个裁」。
  ③ 分割是**一换多**（一个框 → N 张图 + 摘掉原拼图），走的是
     「先 attach 再按 asset_id 删原图」，不是 `replace_index`。
  ④ 顺带修：「自动识别拼图并拆块」在多框时原来会**静默退回整页重切**，
     成功分支还把已调好的框全清掉。

**判据**
  A01 一换多之后：张数 = 原张数 - 1 + N，原 asset 已不在 figures，
      且各挂载点**无重复**（重复 = 入库后同一位置两个 seq，组卷随机挑）
  A02 反向断言：`replace_index` + 多张必须被拒 —— 这就是前端不能走 replace 的理由。
      这条红了说明后端放宽了限制，那时才该重新考虑前端怎么走
  A03 按 `asset_id` 定位原图在本题内**唯一**（不是"碰巧只有一张"）
  A04 验收**不留痕**：跑前跑后对象存储文件数一致（见下）
  F01 「分割选项」按钮在「裁剪这 N 个框」之后（位置断言，不是关键词存在）
  F02 按钮只在**恰好一个框**时可用（`pendingRects.length !== 1`）
  F03 `isReplace` 排除了分割（`splitFromAsset.value == null`）
  F04 `submit()` 里 `deleteFigure` 出现在 `attachItemFigures` **之后**
  F05 `splitFromAsset` 只在 `mode === 'item'` 时取来源（整页框选不误删别的图）
  F06 `autoSplit` 多框时 return，不再静默整页重切
  F07 配图卡「调整」在「一键分割」之前，且传的是 `figIndex`
  F08 `FigureCropDialog` 以 `intent="adjust"` + `:replace-index` 挂载
  F09 图变更后走同一个 `onFiguresChanged`（整题刷新预览，别只改 item）

★ A 组所有写操作都在 `transaction.atomic()` + `set_rollback(True)` 里：
  数据一定回滚。
★★ 但 `crop_figure()` 是**先落文件再落行**，回滚行不动文件 —— 第一版每跑一次
  就往存储里留 4 张 `*.png`（实测 5114 → 5118，DB 行数不变，所以肉眼看不出来）。
  现在出了事务按 `oss_key` 自己删，并用 A04 把「跑前跑后文件数一致」变成判据。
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
# ★ 存储根必须显式给：不给时 `storage.py` 的默认值指向别处，
#   页图就报「对象不存在」—— 那是**环境配错**，不是数据没了。
#   本轮第一版就因此把样本判成「活库里没有可切的拼图」。
os.environ.setdefault("ZF_STORAGE_ROOT", str(ROOT / "server" / ".zf-storage"))

import django  # noqa: E402

django.setup()

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from django.db import transaction  # noqa: E402

from apps.common.exceptions import ZfError  # noqa: E402
from apps.ingest import pipeline  # noqa: E402
from apps.ingest import pages as PG  # noqa: E402
from apps.ingest.models import IngestItem  # noqa: E402

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _points(figs: list[dict]) -> list[str]:
    return [str(f.get("attach_point") or "") for f in figs]


# ══════════════════════════════════════════════════════════════
#  A · 一换多的落库语义
# ══════════════════════════════════════════════════════════════

def iter_samples(limit: int = 40):
    """产出「OPTIONS 拼图 + 有页内坐标」的未入库样本，最多 `limit` 条。

    ★ 必须是**生成器**：活库里有些老批次的页图文件已被清理（
      `StorageError: 对象不存在`），一条读不出来就换下一条 ——
      拿第一条直接判死，结论就是「这个功能没有样本可验」，而其实有。
    """
    n = 0
    for it in (IngestItem.objects.select_related("batch")
               .filter(question__isnull=True).order_by("-id")[:800]):
        if not it.batch or it.batch.status == "COMPLETED":
            continue
        for i, f in enumerate((it.raw_segment or {}).get("figures") or []):
            if (str(f.get("attach_point") or "") == "OPTIONS"
                    and f.get("bbox_px") and f.get("asset_id")
                    and not f.get("confirmed_at")):
                yield it, i
                n += 1
                break
        if n >= limit:
            return


def _storage_file_count() -> int | None:
    """本地存储后端里一共有多少个文件。非本地后端返回 None（不假装量过）。

    ★ 为什么要量：`crop_figure()` 是**先落文件再落行**，`set_rollback` 只回滚行。
      不量的话，「已回滚」这句话只能靠读代码相信 —— 而第八轮已经吃过一次
      「说好 dry-run、实际传了图」（V-114）。
    """
    from apps.media.storage import get_backend

    root = getattr(get_backend(), "root", None)
    if root is None:
        return None
    p = Path(str(root))
    return sum(1 for f in p.rglob("*") if f.is_file()) if p.exists() else 0


def _delete_files(keys: list[str]) -> int:
    """把裁出来的图从对象存储删掉（行已回滚，文件不会自己消失）。"""
    from apps.media.storage import get_backend

    backend = get_backend()
    n = 0
    for k in keys:
        try:
            if backend.delete(k):
                n += 1
        except Exception:  # noqa: BLE001
            pass
    return n


def _page_readable(batch, page: int) -> bool:
    """这只批次的页图能不能读出来。

    ★ 活库里有些老批次的页图**文件已被清理**（行还在），
      `suggest_montage` 会抛 `StorageError: 对象不存在`。
      先探一下再断言：在断言中途炸掉会让已记录的判据重复出现，
      结论看起来像「代码坏了」，而其实是「这条样本没文件」。
    """
    from apps.media.storage import get_backend
    try:
        asset, _w, _h = PG.ensure_page_asset(batch, page)
        get_backend().get(asset.oss_key)
        return True
    except Exception:  # noqa: BLE001
        return False


def part_one_to_many() -> None:
    picked = None
    skipped = 0
    for it, i in iter_samples():
        page = ((it.raw_segment or {})["figures"][i].get("page") or 1)
        if _page_readable(it.batch, page):
            picked = (it, i)
            break
        skipped += 1
    if picked is None:
        for k in ("A01", "A02", "A03"):
            check(f"{k} 一换多", False,
                  f"活库里没有**页图可读**的 OPTIONS 拼图样本（跳过 {skipped} 条）")
        return

    item, idx = picked
    batch = item.batch
    fig = (item.raw_segment or {})["figures"][idx]
    rect = [float(x) for x in fig["bbox_px"]]
    page = fig.get("page") or 1
    org_id, user = item.org_id, batch.created_by

    # ★ 回滚只回滚**行**：`crop_figure()` 先把 PNG 写进对象存储、再建 Asset 行，
    #   行回滚了文件不会自己消失。这里记下 key，出了事务自己删。
    keys: list[str] = []
    files_before = _storage_file_count()

    with transaction.atomic():
        sug = PG.suggest_montage(batch, page, rect)
        blocks = (sug.get("blocks") or [])[:4]
        if len(blocks) < 2:
            for k in ("A01", "A02", "A03"):
                check(f"{k} 一换多", False,
                      f"样本 item={item.id} 切不出块：{sug.get('reason')}")
            transaction.set_rollback(True)
            return

        cropped = [PG.crop_figure(batch, page, b["rect"])[0] for b in blocks]
        keys = [a.oss_key for a in cropped]
        before = _points((IngestItem.objects.get(pk=item.id).raw_segment
                          or {}).get("figures") or [])
        # 前端 `doSplitOptions` 的点位分配：有字母用字母，没字母按**空位**顺次
        used = set(before)
        free = [c for c in "ABCDEFGH" if f"OPTION_{c}" not in used]
        points: list[str] = []
        for i, b in enumerate(blocks):
            letter = b.get("label")
            if letter and f"OPTION_{letter}" not in used:
                points.append(f"OPTION_{letter}")
                used.add(f"OPTION_{letter}")
            elif free:
                c = free.pop(0)
                points.append(f"OPTION_{c}")
                used.add(f"OPTION_{c}")
            else:
                points.append("")

        orig_aid = int(fig["asset_id"])
        r = pipeline.attach_figures(
            org_id=org_id, user=user, item_id=item.id,
            figures=[{"asset_id": a.id, "attach_point": p}
                     for a, p in zip(cropped, points)],
            replace_index=None,
        )
        figs2 = r["item"].get("figures") or []

        # 前端 submit 的做法：按 asset_id 定位原图（**不是** attach_point ——
        # 一题里可能有多张 OPTIONS，那会删错一张）
        hits = [i for i, f in enumerate(figs2)
                if int(f.get("asset_id") or 0) == orig_aid]
        check("A03 按 asset_id 定位原图在本题内唯一", len(hits) == 1,
              f"origin={orig_aid} 命中 {len(hits)} 处")

        if len(hits) == 1:
            d = pipeline.remove_figure(
                org_id=org_id, user=user, item_id=item.id, index=hits[0])
            figs3 = d["item"].get("figures") or []
        else:
            figs3 = figs2

        pts3 = _points(figs3)
        dup = sorted({p for p in pts3 if p and pts3.count(p) > 1})
        check("A01 一换多：张数 = 原 - 1 + N，原 asset 已移除，挂载点无重复",
              len(figs3) == len(before) - 1 + len(cropped)
              and orig_aid not in {int(f.get("asset_id") or 0) for f in figs3}
              and not dup,
              f"{len(before)} → {len(figs3)}（切 {len(cropped)}）· "
              f"重复点={dup or '无'}")

        # ★ 反向断言：`replace_index` 走不通多张 —— 这是前端必须做「一换多」的理由。
        #   这条红了 = 后端放宽了限制，那时才该重新考虑前端怎么走；
        #   否则前端改成 replace 会静默少挂 N-1 张（或直接 400）。
        raised, msg = False, ""
        try:
            pipeline.attach_figures(
                org_id=org_id, user=user, item_id=item.id,
                figures=[{"asset_id": a.id, "attach_point": p}
                         for a, p in zip(cropped, points)],
                replace_index=0,
            )
        except ZfError as exc:
            raised = True
            msg = str(getattr(exc, "detail", exc))[:70]
        check("A02 replace_index + 多张会被拒（前端不能走 replace）",
              raised, msg or "没有报错 —— 多张替换被放行了")

        transaction.set_rollback(True)

    # ★★ 出了事务再删文件：在事务里删，回滚后文件也没了、行却还在
    #   （那就成了「图打不开」的脏数据）。顺序不能反。
    removed = _delete_files(keys)
    files_after = _storage_file_count()
    if files_after is None:
        check("A04 验收不留痕：对象存储文件数跑前跑后一致", True,
              "非本地存储后端 —— 这条没量，不作数")
    else:
        check("A04 验收不留痕：对象存储文件数跑前跑后一致",
              files_after == files_before,
              f"{files_before} → {files_after}（删掉 {removed} 张裁出来的图）")


# ══════════════════════════════════════════════════════════════
#  F · 前端（位置断言，不是关键词存在）
# ══════════════════════════════════════════════════════════════

def part_frontend() -> None:
    dlg = read("web/src/components/ingest/FigureCropDialog.vue")
    view = read("web/src/views/ImportView.vue")

    i_crop = dlg.find("裁剪这 {{ pendingRects.length }} 个框")
    # ★★ 锚点必须是**代码结构**（`@click="doSplitOptions"`），不能是中文短语
    #   `分割选项` —— 本脚本第一版就锚在短语上，命中的是 `splitFromAsset`
    #   上方那段注释里的「分割选项」，于是 F01/F02 一起误判成红。
    #   这类判据的失败方式很坏：改对了反而红，改坏了可能绿。
    i_split = dlg.find('@click="doSplitOptions"')
    check("F01 「分割选项」在「裁剪这 N 个框」之后",
          0 <= i_crop < i_split,
          f"crop@{i_crop} split-btn@{i_split}")

    # 按钮自己的 disabled：只看 `@click="doSplitOptions"` 之前那一段
    seg = dlg[max(0, i_split - 220):i_split]
    check("F02 分割选项只在恰好一个框时可用",
          "pendingRects.length !== 1" in seg,
          "" if "pendingRects.length !== 1" in seg else seg[-90:])

    m = re.search(r"const isReplace = computed\(\(\) => \((.*?)\)\)", dlg, re.S)
    check("F03 isReplace 排除分割（splitFromAsset == null）",
          bool(m) and "splitFromAsset.value == null" in (m.group(1) if m else ""),
          "")

    sub = dlg[dlg.find("async function submit"):]
    i_attach = sub.find("attachItemFigures")
    i_del = sub.find("deleteFigure")
    check("F04 submit 里先 attach 后 delete（顺序反了会丢原图）",
          0 <= i_attach < i_del,
          f"attach@{i_attach} delete@{i_del}")

    check("F05 来源图只在 mode==='item' 时取（整页框选不误删）",
          "splitFromAsset.value = mode.value === 'item'" in dlg, "")

    auto = dlg[dlg.find("async function autoSplit"):]
    head = auto[:auto.find("busy.value = true")] if "busy.value = true" in auto else auto[:1200]
    check("F06 autoSplit 多框时拒绝（不再静默整页重切）",
          "pendingRects.value.length > 1" in head, "")

    i_adj = view.find("openAdjust(figIndex)")
    i_one = view.find("openSplit(figIndex)")
    check("F07 配图卡「调整」在「一键分割」之前",
          0 <= i_adj < i_one, f"adjust@{i_adj} split@{i_one}")

    # ★ 第十一轮起「添加」与「调整」共用**同一个**弹窗实例，意图由
    #   `cropIntent` 传（写死两份 `<FigureCropDialog intent="adjust">` 会让
    #   两个实例的 `item` 指向不同的题 —— 调 A 题却改了 B 题）。
    #   所以判据从「有没有字面 intent="adjust"」改成三件事：
    #   ① 意图是绑定进来的；② replace-index 跟选中图走；③ 全页只有一份实例。
    #   ★ 数实例必须只数**行首标签**：文件里还有一句注释写着
    #   「见下面的 `<FigureCropDialog>`」，按子串数会多数出一个，
    #   于是「只有一份」这条判据永远红 —— 判据锚在文案上的老毛病。
    m2 = re.search(r'<FigureCropDialog[\s\S]{0,400}?:intent="cropIntent"'
                   r'[\s\S]{0,200}?:replace-index="adjustIndex"', view)
    n_inst = len(re.findall(r"^\s*<FigureCropDialog\b", view, re.M))
    sets_adjust = "cropIntent.value = 'adjust'" in view
    check("F08 弹窗由 cropIntent 驱动 + replace-index 跟选中图 + 全页仅一份实例",
          bool(m2) and sets_adjust and n_inst == 1,
          f"绑定={bool(m2)} openAdjust设adjust={sets_adjust} 实例数={n_inst}")

    check("F09 图变更后走同一个 onFiguresChanged（整题刷新预览）",
          view.count('@done="onFiguresChanged"') == 1
          and view.count('@updated="onFiguresChanged"') == 1,
          f"done={view.count('@done=\"onFiguresChanged\"')} "
          f"updated={view.count('@updated=\"onFiguresChanged\"')}")

    # ★★ F10/F11：这两条是**真机点过一次才发现的缺陷**（第九轮自查）。
    #   `doSplitOptions` 第一版把「空位」写成先算一个 `free` 数组再 `shift()`，
    #   于是：① `shift()` 给的是裸字母 `'C'`，直接当成挂载点 → 下拉框印出
    #   孤零零的「C」（枚举里没这个值，Element Plus 就把原值显示出来），
    #   提交时后端收到一个不存在的挂载点；② 前面按字母挂掉的 A/B 已进 `used`，
    #   但预先算好的 `free` 不会跟着变 → 第 3 块再发一个 A（两份 `OPTION_A`）。
    #   两条都不报错、按钮还是亮的 —— 只能靠「空位现算 + 必须是枚举值」判死。
    body = dlg[dlg.find("async function doSplitOptions"):]
    body = body[:body.find("\nfunction ")] if "\nfunction " in body else body
    # ★ 先把**注释行**去掉再判：代码里那段解释「第一版就是这么错的」的注释
    #   本身含 `free.shift()` 四个字。第一版判据不剥注释 → 正解被注释判红，
    #   与 V-115 是同一个错法（判据锚在文案上），所以这里连注释一起处理掉。
    code_only = "\n".join(
        ln for ln in body.splitlines()
        if not ln.strip().startswith(("//", "*", "/*"))
    )
    check("F10 空位**现算**（不许预先建 free 数组再 shift）",
          "nextFreePoint" in code_only and "free.shift()" not in code_only,
          "" if "nextFreePoint" in code_only else "空位还是预先算的数组")
    check("F11 两条分支产出的都是 OPTION_ 枚举值，且占位进 used",
          'point = `OPTION_${letter}`' in body
          and "point = nextFreePoint()" in body
          and "used.add(point)" in body,
          "")


# ══════════════════════════════════════════════════════════════

def main() -> int:
    print("=" * 68)
    print("第九轮 · 调整入口 + 分割选项")
    print("=" * 68)
    part_one_to_many()
    print("-" * 68)
    part_frontend()
    print("-" * 68)
    ok = sum(1 for _n, o, _d in _results if o)
    bad = len(_results) - ok
    print(f"PASS {ok} / FAIL {bad}")
    if bad:
        for n, o, d in _results:
            if not o:
                print(f"  ✗ {n}  → {d}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
