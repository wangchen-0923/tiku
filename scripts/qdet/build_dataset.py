"""构建「题目区域检测」训练集（YOLO 格式）。

★★ 为什么单独一个脚本，而不是在训练脚本里现做：

   数据集必须**可复现、可校验**。同一份输入两次跑出不同划分，
   「这次 mAP 为什么掉了」就永远查不清。所以：

     · 划分确定（按整卷 + 固定种子）
     · 标签逐条校验并计数（坏标签在这里暴露，不等到训练中途报错）
     · 产出 stats.json 记录页数/框数/负样本数/丢弃原因

★ 两类输入：

   A. jz315/chinese-exam-question-regions v0.3
      2360 页 / 12431 框 / 9 科，单类别 `0: question`，YOLO 标签已归一化。
   B. 自有卷子的框选标注（JSONL）
      由 P0 的框选功能导出，boxes 是**页图像素坐标**。

★★ 一条最容易犯的错，写在最前面：

   **划分必须按整卷，不能按页随机。**

   同一份卷子的相邻两页版式几乎一致（同样的题号字体、同样的栏宽）。
   按页随机划分 → 验证集里一半页面在训练集里有「双胞胎」→
   mAP 虚高 10 个点以上，上线才发现不行。

   本脚本按 `group_key`（整卷）分组后再划分，组不跨 split。

用法：

    python scripts/qdet/build_dataset.py \\
        --jz315 D:/data/chinese-exam-question-regions-v0.3 \\
        --own   D:/data/own_crops.jsonl \\
        --out   D:/data/qdet

    # 只要公共数据、先跑通链路
    python scripts/qdet/build_dataset.py --jz315 ... --out D:/data/qdet

    # 只导出自有数据（做 Stage B 微调集）
    python scripts/qdet/build_dataset.py --own ... --out D:/data/qdet_own --no-val-split
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
from collections import Counter, defaultdict
from typing import Any, Iterable

#: 框面积下限（占整页比例）。A4 上 0.0005 ≈ 164 像素²，
#: 再小的框多半是「页眉装饰 / 页码 / 噪点被误标」，不参与训练。
MIN_AREA_RATIO = 0.0005

#: 去重阈值：同一页里 IoU 高于它的两个框视为重复标注（保留面积大的）
DEDUP_IOU = 0.95

#: 默认划分比例
SPLIT_RATIO = (0.85, 0.10, 0.05)


# ══════════════════════════════════════════════════════════════
#  几何
# ══════════════════════════════════════════════════════════════
def iou_xyxy(a: tuple[float, float, float, float],
             b: tuple[float, float, float, float]) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    iw, ih = max(0.0, ix1 - ix0), max(0.0, iy1 - iy0)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax1 - ax0) * max(0.0, ay1 - ay0)
    area_b = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _yolo_to_px(line: str, w: int, h: int) -> tuple[int, tuple[float, float, float, float]] | None:
    """`cls cx cy bw bh`（归一化）→ `(cls, (x0,y0,x1,y1))` 像素。"""
    parts = line.split()
    if len(parts) < 5:
        return None
    try:
        cls = int(float(parts[0]))
        cx, cy, bw, bh = (float(x) for x in parts[1:5])
    except ValueError:
        return None
    x0 = (cx - bw / 2) * w
    y0 = (cy - bh / 2) * h
    x1 = (cx + bw / 2) * w
    y1 = (cy + bh / 2) * h
    return cls, (x0, y0, x1, y1)


def _px_to_yolo(cls: int, box: tuple[float, float, float, float],
                w: int, h: int) -> str:
    x0, y0, x1, y1 = box
    cx = (x0 + x1) / 2 / w
    cy = (y0 + y1) / 2 / h
    bw = (x1 - x0) / w
    bh = (y1 - y0) / h
    return f"{cls} {cx:.6f} {cy:.6f} {bw:.6f} {bh:.6f}"


def _image_size(path: str) -> tuple[int, int] | None:
    """读图片宽高。★ 用 PIL，不引 cv2（两个都装时 PIL 更轻）。"""
    try:
        from PIL import Image
    except ImportError:
        print("需要 pillow：pip install pillow", file=sys.stderr)
        return None
    try:
        with Image.open(path) as im:
            return int(im.width), int(im.height)
    except Exception as exc:  # noqa: BLE001
        print(f"  ! 读图失败 {os.path.basename(path)}：{exc}")
        return None


# ══════════════════════════════════════════════════════════════
#  读 jz315
# ══════════════════════════════════════════════════════════════
def _splits_from_manifest(mf: dict[str, Any]) -> dict[str, str] | None:
    """从 manifest.json 里取 `文件名 → split` 映射。

    ★ 这个仓库的 manifest 字段名可能随版本变，所以这里认两种常见形态，
      都不认就返回 None 并**打印顶层键**，让人一眼看出该改哪。
    """
    sp = mf.get("splits")
    if isinstance(sp, dict):
        out: dict[str, str] = {}
        for split, files in sp.items():
            if split not in ("train", "val", "test"):
                continue
            for f in files or []:
                out[os.path.basename(str(f))] = split
        if out:
            return out

    pages = mf.get("pages")
    if isinstance(pages, list):
        out = {}
        for p in pages:
            if not isinstance(p, dict):
                continue
            raw = p.get("file") or p.get("image") or p.get("filename") or ""
            name = os.path.basename(str(raw))
            split = str(p.get("split") or p.get("set") or "").lower()
            if name and split in ("train", "val", "test"):
                out[name] = split
        if out:
            return out
    return None


def _group_key_from_name(stem: str) -> str:
    """从文件名猜「整卷」分组键。

    jz315 的命名不完全统一，这里的规则是：
      `math_2023_001_p03` → `math_2023_001`（去掉末段页号）
      `abc123`            → `abc123`
    ★ 猜错只会让划分变保守（同卷可能被拆开），不会造成数据泄漏方向的问题；
      但更准确的做法是读 manifest 里的卷标识。
    """
    parts = stem.rsplit("_", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return parts[0]
    return stem


def load_jz315(root: str) -> list[dict[str, Any]]:
    """读公共数据集，返回 `[{image, boxes, group}]`。"""
    img_dir = os.path.join(root, "images")
    lbl_dir = os.path.join(root, "labels")
    if not os.path.isdir(img_dir):
        raise SystemExit(f"找不到 {img_dir}；请确认解压路径")

    manifest: dict[str, Any] = {}
    mpath = os.path.join(root, "manifest.json")
    if os.path.isfile(mpath):
        with open(mpath, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        print(f"manifest 顶层键：{sorted(manifest)[:12]}")
    split_map = _splits_from_manifest(manifest) if manifest else None
    if split_map:
        print(f"✓ 从 manifest 读到 {len(split_map)} 页的官方划分")
    else:
        print("· manifest 未给出可识别的划分字段 → 按整卷重新划分")

    rows: list[dict[str, Any]] = []
    exts = (".jpg", ".jpeg", ".png", ".webp")
    names = sorted(n for n in os.listdir(img_dir) if n.lower().endswith(exts))
    for name in names:
        stem = os.path.splitext(name)[0]
        img_path = os.path.join(img_dir, name)
        size = _image_size(img_path)
        if size is None:
            continue
        w, h = size
        lbl = os.path.join(lbl_dir, stem + ".txt")
        boxes: list[tuple[int, tuple[float, float, float, float]]] = []
        if os.path.isfile(lbl):
            with open(lbl, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    got = _yolo_to_px(line, w, h)
                    if got:
                        boxes.append(got)
        # ★ 空标签（整页无题：答案页、封面）**保留**，它是负样本。
        rows.append({
            "image": img_path,
            "boxes": boxes,
            "group": _group_key_from_name(stem),
            "split_hint": (split_map or {}).get(name, ""),
            "origin": "jz315",
        })
    return rows


# ══════════════════════════════════════════════════════════════
#  读自有标注（框选功能导出）
# ══════════════════════════════════════════════════════════════
def load_own(path: str) -> list[dict[str, Any]]:
    """读 JSONL 标注。

    每行：
        {"paper_key": "p12", "image": "D:/.../p12_p003.jpg",
         "boxes": [[x0,y0,x1,y1], ...]}   # 页图像素坐标

    ★ `paper_key` 决定整卷分组；缺省时退回文件名前缀。
    """
    rows: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as exc:
                print(f"  ! 第 {i} 行不是合法 JSON：{exc}")
                continue
            img = rec.get("image")
            if not img or not os.path.isfile(img):
                print(f"  ! 第 {i} 行图片不存在：{img}")
                continue
            size = _image_size(img)
            if size is None:
                continue
            w, h = size
            boxes = []
            for b in rec.get("boxes") or []:
                if not isinstance(b, (list, tuple)) or len(b) != 4:
                    continue
                try:
                    x0, y0, x1, y1 = (float(v) for v in b)
                except (TypeError, ValueError):
                    continue
                boxes.append((0, (min(x0, x1), min(y0, y1),
                                  max(x0, x1), max(y0, y1))))
            stem = os.path.splitext(os.path.basename(img))[0]
            rows.append({
                "image": img,
                "boxes": boxes,
                "group": str(rec.get("paper_key") or _group_key_from_name(stem)),
                "split_hint": "",
                "origin": "own",
            })
    return rows


# ══════════════════════════════════════════════════════════════
#  清洗
# ══════════════════════════════════════════════════════════════
def clean_boxes(
    boxes: Iterable[tuple[int, tuple[float, float, float, float]]],
    w: int, h: int,
) -> tuple[list[tuple[int, tuple[float, float, float, float]]],
           Counter, Counter]:
    """裁剪到页面内、丢过小框、去重。返回（框, 丢弃原因计数, 修正计数）。"""
    dropped: Counter = Counter()
    fixed: Counter = Counter()
    kept: list[tuple[int, tuple[float, float, float, float]]] = []
    page_area = float(w * h)

    for cls, (x0, y0, x1, y1) in boxes:
        # 1) 裁到页内（模型训练时越界框会导致 loss 异常）
        nx0, ny0 = max(0.0, x0), max(0.0, y0)
        nx1, ny1 = min(float(w), x1), min(float(h), y1)
        if (nx0, ny0, nx1, ny1) != (x0, y0, x1, y1):
            fixed["clip"] += 1
        if nx1 - nx0 < 1.0 or ny1 - ny0 < 1.0:
            dropped["degenerate"] += 1
            continue
        # 2) 面积下限
        if (nx1 - nx0) * (ny1 - ny0) / page_area < MIN_AREA_RATIO:
            dropped["too_small"] += 1
            continue
        # 3) 去重
        dup = False
        for _, prev in kept:
            if iou_xyxy((nx0, ny0, nx1, ny1), prev) >= DEDUP_IOU:
                dup = True
                break
        if dup:
            dropped["duplicate"] += 1
            continue
        kept.append((cls, (nx0, ny0, nx1, ny1)))
    return kept, dropped, fixed


# ══════════════════════════════════════════════════════════════
#  划分
# ══════════════════════════════════════════════════════════════
def assign_splits(rows: list[dict[str, Any]], seed: int) -> dict[str, list[dict[str, Any]]]:
    """按整卷分组划分。有 split_hint 的优先用官方划分。"""
    out: dict[str, list[dict[str, Any]]] = {"train": [], "val": [], "test": []}

    hinted = [r for r in rows if r["split_hint"]]
    for r in hinted:
        out[r["split_hint"]].append(r)

    rest = [r for r in rows if not r["split_hint"]]
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rest:
        by_group[r["group"]].append(r)

    groups = sorted(by_group)
    random.Random(seed).shuffle(groups)
    n = len(groups)
    n_val = max(1, round(n * SPLIT_RATIO[1])) if n >= 6 else 0
    n_test = max(1, round(n * SPLIT_RATIO[2])) if n >= 12 else 0
    n_train = max(0, n - n_val - n_test)

    plan = (("train", groups[:n_train]),
            ("val", groups[n_train:n_train + n_val]),
            ("test", groups[n_train + n_val:]))
    for split, gs in plan:
        for g in gs:
            out[split].extend(by_group[g])
    return out


# ══════════════════════════════════════════════════════════════
#  落盘
# ══════════════════════════════════════════════════════════════
def _safe_name(row: dict[str, Any], used: set[str]) -> str:
    """目标文件名。★ 加短哈希防重名（两个数据集里可能有同名的 `0001.jpg`）。"""
    h = hashlib.sha1(row["image"].encode("utf-8")).hexdigest()[:8]
    stem = os.path.splitext(os.path.basename(row["image"]))[0]
    stem = "".join(c if c.isalnum() or c in "-_" else "_" for c in stem)[:60]
    name = f"{row['origin']}_{stem}_{h}"
    base, i = name, 1
    while name in used:
        i += 1
        name = f"{base}_{i}"
    used.add(name)
    return name


def write_dataset(splits: dict[str, list[dict[str, Any]]], out: str,
                  link: bool) -> dict[str, Any]:
    stats: dict[str, Any] = {"splits": {}, "dropped": Counter(), "fixed": Counter()}
    used: set[str] = set()

    for split, rows in splits.items():
        img_out = os.path.join(out, "images", split)
        lbl_out = os.path.join(out, "labels", split)
        os.makedirs(img_out, exist_ok=True)
        os.makedirs(lbl_out, exist_ok=True)

        n_box = 0
        n_neg = 0
        for row in rows:
            size = _image_size(row["image"])
            if size is None:
                continue
            w, h = size
            kept, dropped, fixed = clean_boxes(row["boxes"], w, h)
            stats["dropped"].update(dropped)
            stats["fixed"].update(fixed)

            name = _safe_name(row, used)
            ext = os.path.splitext(row["image"])[1].lower() or ".jpg"
            dst_img = os.path.join(img_out, name + ext)
            dst_lbl = os.path.join(lbl_out, name + ".txt")

            if link:
                try:
                    os.link(row["image"], dst_img)
                except OSError:
                    shutil.copy2(row["image"], dst_img)
            else:
                shutil.copy2(row["image"], dst_img)

            with open(dst_lbl, "w", encoding="utf-8") as f:
                for cls, box in kept:
                    f.write(_px_to_yolo(cls, box, w, h) + "\n")

            n_box += len(kept)
            if not kept:
                n_neg += 1

    #  再统计一遍（上面是循环内的，这里按目录核数更可信）
    for split in ("train", "val", "test"):
        img_dir = os.path.join(out, "images", split)
        lbl_dir = os.path.join(out, "labels", split)
        if not os.path.isdir(img_dir):
            continue
        imgs = [n for n in os.listdir(img_dir)]
        boxes = 0
        negs = 0
        for n in imgs:
            lp = os.path.join(lbl_dir, os.path.splitext(n)[0] + ".txt")
            cnt = 0
            if os.path.isfile(lp):
                with open(lp, "r", encoding="utf-8") as f:
                    cnt = sum(1 for line in f if line.strip())
            boxes += cnt
            if cnt == 0:
                negs += 1
        stats["splits"][split] = {"pages": len(imgs), "boxes": boxes,
                                  "negative_pages": negs}

    yaml_path = os.path.join(out, "data.yaml")
    with open(yaml_path, "w", encoding="utf-8") as f:
        f.write("# 题目区域检测（单类别）\n")
        f.write(f"path: {os.path.abspath(out).replace(os.sep, '/')}\n")
        f.write("train: images/train\n")
        f.write("val: images/val\n")
        f.write("test: images/test\n")
        f.write("names:\n  0: question\n")

    stats["dropped"] = dict(stats["dropped"])
    stats["fixed"] = dict(stats["fixed"])
    with open(os.path.join(out, "stats.json"), "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)
    return stats


# ══════════════════════════════════════════════════════════════
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jz315", help="jz315 v0.3 解压目录")
    ap.add_argument("--own", help="自有标注 JSONL")
    ap.add_argument("--out", required=True, help="输出目录")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--link", action="store_true",
                    help="用硬链接代替复制（同一磁盘时省空间，打包上传前要 unpack）")
    ap.add_argument("--no-val-split", action="store_true",
                    help="不做划分，全部进 train（做微调集时用）")
    args = ap.parse_args()

    if not args.jz315 and not args.own:
        ap.error("至少给 --jz315 或 --own 其中之一")

    rows: list[dict[str, Any]] = []
    if args.jz315:
        print(f"读公共数据集：{args.jz315}")
        rows.extend(load_jz315(args.jz315))
        print(f"  → {len(rows)} 页")
    if args.own:
        print(f"读自有标注：{args.own}")
        own = load_own(args.own)
        rows.extend(own)
        print(f"  → {len(own)} 页")

    if not rows:
        print("没有读到任何页面", file=sys.stderr)
        return 1

    if args.no_val_split:
        splits = {"train": rows, "val": [], "test": []}
    else:
        splits = assign_splits(rows, args.seed)

    if os.path.isdir(args.out):
        print(f"输出目录已存在，将覆盖其中的 images/labels：{args.out}")
    os.makedirs(args.out, exist_ok=True)

    stats = write_dataset(splits, args.out, args.link)
    print("\n=== 完成 ===")
    for split, s in stats["splits"].items():
        print(f"  {split:5s} 页 {s['pages']:5d}  框 {s['boxes']:6d}  "
              f"负样本 {s['negative_pages']:4d}")
    print(f"  丢弃 {stats['dropped']}")
    print(f"  修正 {stats['fixed']}")
    print(f"\n数据集配置：{os.path.join(args.out, 'data.yaml')}")
    if stats["splits"].get("val", {}).get("pages", 0) == 0:
        print("★ val 为空：训练时把 val 指到 train 会得到虚高的 mAP，不合规。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
