"""把「第八轮」的选项图组自动拆分判据补跑在**已导入、尚未入库**的批次上。

    # 只看会怎么变（默认 dry-run，一个字都不写）
    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" ZF_DB_PORT=15433 ZF_CACHE=locmem \
      <py3.12> scripts/backfill_option_split.py --batch 6039
    # 真改
    ... --batch 6039 --apply

## 为什么需要它

第八轮改了 `pipeline._maybe_auto_split()`：字母没认全时，若块数 = 选项数
且块排成填满的网格，就按阅读顺序补 A/B/C/D 直接拆。但**已解析过的批次**
里 `raw_segment.figures` 还停在旧判据的结果上（`auto_split="NOT_READY_NO_LABEL"`
+ 待确认），重跑新代码对它们不起作用 —— 老师会以为「改了但我还是要点确认」。
重新上传能生效，但那意味着把已校对的 50 多道题重做一遍。所以给一条补跑的窄路。

## 三条自我限制（每一条都是为了防止「批量改坏」）

1. **必须显式 `--batch <id>`**。不支持「扫全库找候选」—— 本项目吃过
   「按名字/条件找既有实体再批量改」的亏，出事时连改过哪些都说不清。
2. **只碰一种图**：`attach_point == "OPTIONS"` 且 `attach_debug.auto_split ==
   "NOT_READY_NO_LABEL"` 且 `auto_split_labelled == 0`。
   ★ `labelled == 0` 是关键：当时一个字母都没认出来，所以现在「按网格顺序」
     判断与当时同样成立。若当时认出了部分字母（哪怕配不全），一律不动 ——
     这次补跑拿不到那份 OCR 结果，硬跑等于用更少的证据覆盖更多的证据。
3. **只碰未入库的题**（`question_id is null` 且批次未 COMPLETED）。
   入库的题配图已在 `QuestionImage` 上，改 `raw_segment` 没有任何用处，
   只会让两边不一致。

★ 复用 `_maybe_auto_split()` 本体，不复制判据。判据只有一份（第八轮）。
★ 幂等：补跑成功后原图已被 N 张替代，`auto_split` 字段不再是
  `NOT_READY_NO_LABEL`，再跑一次不会重复拆。
"""

from __future__ import annotations

import argparse
import io
import os
import sys
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")
# ★★ 必须指定存储根：不指定时 settings 会落到别的目录，于是每一张图都
#   `StorageError: 对象不存在`，而脚本若把这句当成「这张跳过」，
#   最后就打印「命中 0 张」—— 看起来像「没有需要补的」，实测踩过一次。
os.environ.setdefault("ZF_STORAGE_ROOT", str(ROOT / "server" / ".zf-storage"))

import django  # noqa: E402

django.setup()

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from apps.ingest import pipeline as PL  # noqa: E402
from apps.ingest.models import IngestBatch, IngestBatchStatus, IngestItem  # noqa: E402

#: 允许补跑的形态（见文件头第 2 条）。
_TARGET_SPLIT_STATE = "NOT_READY_NO_LABEL"


@contextmanager
def _no_side_effects(*, enabled: bool):
    """dry-run 时把「落文件 / 加引用」换成假的 —— **只算判据，不碰存储**。

    ★★ 为什么非有不可：`_maybe_auto_split()` 会 `MediaService.upload_directly()`
      把切出来的图真的传上去，`_attach_asset_ref()` 还会把 `ref_count` 加 1。
      第一版 dry-run 没挡这两步，结果是「说好不写库」，存储里却留下 24 张
      没人引用的 `split-p*.png`、DB 里 24 行 `ref_count=1` 的 asset ——
      正是本项目「dry-run 留下永久资产」的老毛病。
    """
    if not enabled:
        yield
        return

    from apps.media.services import MediaService

    class _Dummy:
        def __init__(self, n: int) -> None:
            self.id = -1000 - n

    seq = {"n": 0}
    orig_upload = MediaService.upload_directly
    orig_ref = PL._attach_asset_ref

    def _fake_upload(**_kwargs):  # noqa: ANN003
        seq["n"] += 1
        return _Dummy(seq["n"])

    MediaService.upload_directly = staticmethod(_fake_upload)
    PL._attach_asset_ref = lambda **_kw: None  # noqa: ARG005
    try:
        yield
    finally:
        MediaService.upload_directly = orig_upload
        PL._attach_asset_ref = orig_ref


def _pickable(fig: dict) -> bool:
    if str(fig.get("attach_point") or "") != "OPTIONS":
        return False
    dbg = fig.get("attach_debug") or {}
    if str(dbg.get("auto_split") or "") != _TARGET_SPLIT_STATE:
        return False
    if int(dbg.get("auto_split_labelled") or 0) != 0:
        return False
    return bool(dbg.get("montage_candidate"))


def run_one(*, batch: IngestBatch, item: IngestItem, apply: bool,
            org_id: int, user) -> list[str]:
    """补跑一题。返回给人看的行（`--apply` 时才写库）。"""
    from PIL import Image

    from apps.ingest.pages import montage_block_count
    from apps.media.services import MediaService

    raw = dict(item.raw_segment or {})
    figs = [dict(f) for f in (raw.get("figures") or [])]
    out: list[str] = []
    replaced = 0

    # ★★ 题里已经有 `OPTION_*` 图 → 整题不动。
    #   实测批次 6039 第 30 题：老师已经用「一键分割」手工拆成 OPTION_A~D，
    #   但那张 `OPTIONS` 母图还留在 figures 里（`auto_split` 仍是
    #   `NOT_READY_NO_LABEL`）。补跑会再拆 4 张，同一题出现两份 OPTION_A ——
    #   入库时 `QuestionImage` 会有两个 seq 指向同一挂载点，组卷随机挑一张。
    has_option = any(str(f.get("attach_point") or "").startswith("OPTION_")
                     for f in figs)
    if has_option:
        return ["    已存在 OPTION_A~D（老师手工拆过或按字母挂好）→ 整题跳过"]

    # ★★ 一题多于一张可切拼图 → 整题不动。
    #   「哪张拼图承担 A–D」在没有字母证据时不可知；两张各拆 4 块会出现
    #   两份 OPTION_A~D（实测批次 6039 第 8 题就是两张）。
    #   ★ 落库的旧数据里没有 `option_group_size`（第八轮才加），所以这里
    #     按「候选张数」现数，再作为同名字段喂给 `_maybe_auto_split` 的守卫。
    cands = [i for i, f in enumerate(figs) if _pickable(f)]
    if len(cands) > 1:
        return [f"    本题有 {len(cands)} 张可切拼图 "
                "→ 无法确定哪张对应选项，整题跳过"]

    for i in cands:
        f = figs[i]
        asset_id = f.get("asset_id")
        try:
            data = MediaService.read_bytes(org_id=org_id, asset_id=asset_id)
            im = Image.open(io.BytesIO(data))
        except Exception as exc:  # noqa: BLE001
            # ★ 读不出来**不是**「这张不用补」：要么存储根配错了（整批都会报），
            #   要么源文件真丢了。两者都该让人看见，不许算进「无变化」。
            raise RuntimeError(
                f"图#{i + 1} asset={asset_id} 读不出来："
                f"{type(exc).__name__}: {exc}"[:200]) from exc
        img = {
            "xref": asset_id, "page": f.get("page") or 1, "data": data,
            "bbox": f.get("bbox"), "width": im.width, "height": im.height,
            "ext": "png",
        }
        # ★ 让守卫看见「本题到目前为止已有什么」：`raw["figures"]` 每轮同步一次。
        raw["figures"] = figs
        with _no_side_effects(enabled=not apply):
            rows = PL._maybe_auto_split(  # noqa: SLF001
                org_id=org_id, user=user, item=raw, meta={"option_labels": []},
                img=img,
                binding={"attach_point": "OPTIONS",
                         "method": "OPTION_EMPTY_TEXT", "confidence": 0.9,
                         "debug": {"option_group_size": len(cands)}},
                block_count=int(montage_block_count(im)),
                row=f,
            )
        if len(rows) == 1:
            why = str((rows[0].get("attach_debug") or {})
                      .get("auto_split_reason") or "仍不达标")
            out.append(f"    图#{i + 1} {im.width}x{im.height} → 不拆（{why}）")
            continue
        pts = ",".join(str(r.get("attach_point")) for r in rows)
        conf = rows[0].get("binding_confidence")
        out.append(f"    图#{i + 1} {im.width}x{im.height} → 拆成 {len(rows)} 张"
                   f"（{pts}，置信度 {conf}）")
        figs[i:i + 1] = rows
        replaced += 1

    if replaced and apply:
        raw["figures"] = figs
        item.raw_segment = raw
        item.save(update_fields=["raw_segment", "updated_at"])
    if replaced and not apply:
        out.append(f"    → dry-run：会替换 {replaced} 张原图（未写库）")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="补跑选项图组自动拆分（默认 dry-run）")
    ap.add_argument("--batch", type=int, required=True, help="批次 id（必填）")
    ap.add_argument("--apply", action="store_true", help="真的写库")
    ap.add_argument("--limit", type=int, default=0, help="最多处理几题（0=全部）")
    args = ap.parse_args()

    from django.contrib.auth import get_user_model

    batch = IngestBatch.objects.filter(pk=args.batch).first()
    if batch is None:
        print(f"批次 {args.batch} 不存在")
        return 1
    if batch.status == IngestBatchStatus.COMPLETED:
        print(f"批次 {args.batch} 已完成入库，改 raw_segment 没有意义，拒绝")
        return 1
    user = get_user_model().objects.filter(pk=batch.created_by_id).first() \
        or get_user_model().objects.order_by("id").first()

    qs = IngestItem.objects.filter(batch=batch, question_id__isnull=True) \
        .order_by("id")
    if args.limit:
        qs = qs[: args.limit]
    print(f"批次 {args.batch}（org={batch.org_id}）未入库题 "
          f"{qs.count()} 道{'  【DRY-RUN】' if not args.apply else ''}")
    print("-" * 72)

    hit_items = 0
    hit_figs = 0
    errors: list[str] = []
    for item in qs:
        try:
            lines = run_one(batch=batch, item=item, apply=args.apply,
                            org_id=batch.org_id, user=user)
        except RuntimeError as exc:
            seq = (item.raw_segment or {}).get("printed_seq") or item.id
            errors.append(f"第 {seq} 题（item {item.id}）：{exc}")
            continue
        if not lines:
            continue
        seq = (item.raw_segment or {}).get("printed_seq") or item.id
        print(f"  第 {seq} 题（item {item.id}）")
        for x in lines:
            print(x)
        # ★ 「命中」只算真会拆的题；被前提挡下的题单独打印，不算成绩。
        if any("拆成" in x for x in lines):
            hit_items += 1
            hit_figs += sum(1 for x in lines if "拆成" in x)

    print("-" * 72)
    print(f"命中 {hit_items} 题 / {hit_figs} 张图"
          + ("" if args.apply else "（dry-run，未写库；加 --apply 生效）"))
    if errors:
        print(f"读图失败 {len(errors)} 处（不是「无需补」——先确认存储根）：")
        for e in errors:
            print(f"  ! {e}")
    # ★ 一处读不出来就不算跑成功：整批都报同一个错时，退出码必须是 1，
    #   否则 CI / 人工都会把它读成「没有可补的图」。
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
