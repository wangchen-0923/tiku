"""评估题目区域检测模型 —— 用业务指标，不看 mAP。

★★ 为什么不用 mAP 做验收：

   mAP50=0.92 完全可能是「召回 0.80 + 误检很少」的模型。
   但对我们来说漏检和误检的代价**完全不对称**：

     漏检一个框  → 老师必须自己补一个框（中断流程，最烦）
     多检一个框  → 老师点一下删除（1 秒）

   所以要的是「宁可多检，不可漏检」，mAP 这个单一数字看不出这件事。

★ 本脚本给出的四个业务指标：

   1. 召回率 recall      = 匹配上的框 / 真实框      ← 最重要，目标 ≥ 0.95
   2. 误检率 fp_rate     = 多出来的框 / 全部预测框   ← 允许到 0.15
   3. 边界误差           = 匹配框的上下边偏差（px）  ← 决定会不会切掉选项行
   4. 可用率 usable_rate = IoU≥0.5 **且** 上下边偏差 ≤ 阈值 的比例
                          （不满足的框老师要手拖，才算真正的人工成本）

★ 还会输出一张阈值扫描表。**这张表才是上线参数**：
  在「召回 ≥ 0.95」的前提下取误检最小的 conf。

用法：

    python scripts/qdet/evaluate.py \\
        --model runs/qdet_a/weights/best.pt \\
        --data  D:/data/qdet/data.yaml \\
        --split val --imgsz 1280
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

#: 阈值扫描范围。★ 起点要低（0.05）：模型对「半道题」的置信度本来就低，
#: 起点高了会看不到低阈值区间里的召回收益。
SWEEP = [0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50]

#: 匹配判据
IOU_MATCH = 0.5

#: 认为「边界可用」的偏差上限（页图像素，200dpi A4）。
#: ★ 15px ≈ 五号字的半个行高：超过它就可能把选项 A 那行切在框外。
EDGE_TOL = 15.0

#: 业务验收线
TARGET_RECALL = 0.95


# ══════════════════════════════════════════════════════════════
def iou(a: tuple[float, float, float, float],
        b: tuple[float, float, float, float]) -> float:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    aa = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    ab = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    u = aa + ab - inter
    return inter / u if u > 0 else 0.0


def _load_yaml(path: str) -> dict[str, Any]:
    try:
        import yaml
    except ImportError:
        yaml = None
    if yaml is not None:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    # 极简兜底：只认 path / val / test
    out: dict[str, Any] = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if ":" in line and not line.strip().startswith("#"):
                k, v = line.split(":", 1)
                out[k.strip()] = v.strip()
    return out


def _resolve_dirs(data_yaml: str, split: str) -> tuple[str, str]:
    cfg = _load_yaml(data_yaml)
    root = str(cfg.get("path") or os.path.dirname(os.path.abspath(data_yaml)))
    rel = str(cfg.get(split) or f"images/{split}")
    img_dir = rel if os.path.isabs(rel) else os.path.join(root, rel)
    lbl_dir = img_dir.replace(f"{os.sep}images{os.sep}", f"{os.sep}labels{os.sep}")
    return img_dir, lbl_dir


def _read_gt(label_path: str, w: int, h: int) -> list[tuple[float, float, float, float]]:
    out = []
    if not os.path.isfile(label_path):
        return out
    with open(label_path, "r", encoding="utf-8") as f:
        for line in f:
            parts = line.split()
            if len(parts) < 5:
                continue
            try:
                cx, cy, bw, bh = (float(x) for x in parts[1:5])
            except ValueError:
                continue
            out.append(((cx - bw / 2) * w, (cy - bh / 2) * h,
                        (cx + bw / 2) * w, (cy + bh / 2) * h))
    return out


def _match(preds: list[tuple[float, float, float, float]],
           gts: list[tuple[float, float, float, float]],
           thr: float) -> tuple[list[tuple[int, int, float]], int]:
    """贪心一对一匹配（按 IoU 从高到低）。返回（匹配对, 未匹配的框数）。"""
    pairs: list[tuple[float, int, int]] = []
    for i, p in enumerate(preds):
        for j, g in enumerate(gts):
            v = iou(p, g)
            if v >= thr:
                pairs.append((v, i, j))
    pairs.sort(reverse=True)
    used_p: set[int] = set()
    used_g: set[int] = set()
    out: list[tuple[int, int, float]] = []
    for v, i, j in pairs:
        if i in used_p or j in used_g:
            continue
        used_p.add(i)
        used_g.add(j)
        out.append((i, j, v))
    return out, len(preds) - len(used_p)


# ══════════════════════════════════════════════════════════════
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True, help="best.pt 或 .onnx")
    ap.add_argument("--data", required=True, help="data.yaml")
    ap.add_argument("--split", default="val", choices=["val", "test", "train"])
    ap.add_argument("--imgsz", type=int, default=1280)
    ap.add_argument("--conf-floor", type=float, default=0.05,
                    help="推理时保留的最低置信度（扫描的起点）")
    ap.add_argument("--iou", type=float, default=0.7, help="NMS IoU")
    ap.add_argument("--device", default="0")
    ap.add_argument("--max-pages", type=int, default=0, help="0=全部")
    args = ap.parse_args()

    try:
        from ultralytics import YOLO
    except ImportError:
        print("缺 ultralytics", file=sys.stderr)
        return 2
    try:
        from PIL import Image
    except ImportError:
        print("缺 pillow", file=sys.stderr)
        return 2

    img_dir, lbl_dir = _resolve_dirs(args.data, args.split)
    if not os.path.isdir(img_dir):
        print(f"找不到图片目录 {img_dir}", file=sys.stderr)
        return 1
    names = sorted(n for n in os.listdir(img_dir)
                   if n.lower().endswith((".jpg", ".jpeg", ".png", ".webp")))
    if args.max_pages:
        names = names[:args.max_pages]
    if not names:
        print("没有图片", file=sys.stderr)
        return 1

    model = YOLO(args.model)

    #  收集所有页的原始预测与 GT，后面按阈值扫
    pages: list[dict[str, Any]] = []
    for k, name in enumerate(names, 1):
        img_path = os.path.join(img_dir, name)
        try:
            with Image.open(img_path) as im:
                w, h = im.width, im.height
        except Exception as exc:  # noqa: BLE001
            print(f"  ! 跳过 {name}：{exc}")
            continue
        gts = _read_gt(os.path.join(lbl_dir, os.path.splitext(name)[0] + ".txt"), w, h)
        r = model.predict(img_path, imgsz=args.imgsz, conf=args.conf_floor,
                          iou=args.iou, device=args.device, verbose=False)[0]
        preds: list[tuple[float, float, float, float]] = []
        confs: list[float] = []
        if r.boxes is not None and len(r.boxes) > 0:
            xyxy = r.boxes.xyxy.cpu().numpy()
            cs = r.boxes.conf.cpu().numpy()
            for box, c in zip(xyxy, cs):
                preds.append((float(box[0]), float(box[1]),
                              float(box[2]), float(box[3])))
                confs.append(float(c))
        pages.append({"name": name, "preds": preds, "confs": confs,
                      "gts": gts, "w": w, "h": h})
        if k % 20 == 0:
            print(f"  已评 {k}/{len(names)} 页")

    print(f"\n共 {len(pages)} 页；真实框 "
          f"{sum(len(p['gts']) for p in pages)}；"
          f"原始预测 {sum(len(p['preds']) for p in pages)}"
          f"（conf≥{args.conf_floor}）")

    # ── 阈值扫描 ──
    print("\n conf   召回    精确    误检率  可用率  上边差  下边差")
    print(" " + "-" * 58)
    rows: list[dict[str, float]] = []
    for conf in SWEEP:
        tp = 0
        fp = 0
        n_pred = 0
        n_gt = 0
        usable = 0
        top_err: list[float] = []
        bot_err: list[float] = []
        for p in pages:
            n_gt += len(p["gts"])
            kept = [(b, c) for b, c in zip(p["preds"], p["confs"]) if c >= conf]
            preds = [b for b, _ in kept]
            n_pred += len(preds)
            pairs, extra = _match(preds, p["gts"], IOU_MATCH)
            tp += len(pairs)
            fp += extra
            for i, j, _v in pairs:
                pr, gt = preds[i], p["gts"][j]
                dt = abs(pr[1] - gt[1])
                db = abs(pr[3] - gt[3])
                top_err.append(dt)
                bot_err.append(db)
                if dt <= EDGE_TOL and db <= EDGE_TOL:
                    usable += 1
        recall = tp / n_gt if n_gt else 0.0
        prec = tp / n_pred if n_pred else 0.0
        fpr = (n_pred - tp) / n_pred if n_pred else 0.0
        usable_rate = usable / n_gt if n_gt else 0.0
        rows.append({"conf": conf, "recall": recall, "prec": prec,
                     "fpr": fpr, "usable": usable_rate})
        print(f" {conf:4.2f}  {recall:6.3f}  {prec:6.3f}  {fpr:6.3f}  "
              f"{usable_rate:6.3f}  {_mean(top_err):6.1f}  {_mean(bot_err):6.1f}")

    # ── 选工作点 ──
    ok = [r for r in rows if r["recall"] >= TARGET_RECALL]
    print("\n=== 建议 ===")
    if ok:
        best = min(ok, key=lambda r: r["fpr"])
        print(f"  conf = {best['conf']:.2f}  "
              f"（召回 {best['recall']:.3f} ≥ {TARGET_RECALL}，"
              f"误检 {best['fpr']:.3f}，可用率 {best['usable']:.3f}）")
    else:
        best = max(rows, key=lambda r: r["recall"])
        print(f"  ★ 没有任何阈值达到召回 {TARGET_RECALL}。最高召回 "
              f"{best['recall']:.3f} @ conf={best['conf']:.2f}。")
        print("    此时不该靠降阈值硬顶 —— 先看错的是哪类页：")
        _dump_misses(pages, best["conf"])
    return 0


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _dump_misses(pages: list[dict[str, Any]], conf: float) -> None:
    """列出漏检最多的页，供人眼复核（判断是模型问题还是标注问题）。"""
    worst: list[tuple[int, str]] = []
    for p in pages:
        kept = [b for b, c in zip(p["preds"], p["confs"]) if c >= conf]
        pairs, _ = _match(kept, p["gts"], IOU_MATCH)
        miss = len(p["gts"]) - len(pairs)
        if miss:
            worst.append((miss, p["name"]))
    worst.sort(reverse=True)
    print("    漏检最多的页：")
    for miss, name in worst[:10]:
        print(f"      {miss} 个  {name}")


if __name__ == "__main__":
    raise SystemExit(main())
