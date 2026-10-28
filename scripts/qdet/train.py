"""训练题目区域检测模型（两阶段）。

★★ 为什么是两阶段，而不是「公共数据 + 自有数据混在一起从零训」：

   Stage A  用 jz315 的 2360 页把模型教会「什么是一个题目区域」
            —— 这是通用能力，公共数据足够。
   Stage B  用我们自己的卷子（框选功能产出的标注）微调
            —— 这是领域适配（中职专业课的图、表、无选项计算题）。

   混在一起训的问题是：自有数据只有几十份卷子，在 2094 张里占比不到 5%，
   梯度会被公共数据淹没，等于没微调。分阶段可以把两边的学习率分开设。

★★ 为什么关掉一堆默认增强（这是文档检测与自然图像检测最大的差别）：

   · mosaic     把 4 张卷子拼一张 → 产生「半道题」的假样本，
                模型会学到「框可以没有上边界」。必须 0。
   · mixup / copy_paste  同上，会造出物理上不存在的卷面。
   · fliplr / flipud     试卷不会镜像、不会倒置。开了等于教模型认错字。
   · degrees     扫描件最多 1–2° 倾斜。给 3 就够，给 90 会让横排变竖排。
   · erasing     随机擦除可能正好擦掉题号 —— 而题号是「框的起点」。
   · hsv_h/s     扫描件没有色相/饱和度变化，开了是纯噪声。
   · hsv_v       保留 0.2：影印深浅、手机拍照曝光差异是真实存在的。

   结果是：这些参数全部由「卷面物理约束」决定，不是调参调出来的。

用法：

    # Stage A：公共数据预训练
    python scripts/qdet/train.py --stage a \\
        --data D:/data/qdet/data.yaml \\
        --model yolo11s.pt --epochs 100 --batch 8 --imgsz 1280

    # Stage B：自有卷子微调（从上一步的 best.pt 起）
    python scripts/qdet/train.py --stage b \\
        --data D:/data/qdet_own/data.yaml \\
        --model runs/qdet_a/weights/best.pt --epochs 40 --lr0 0.0005 --freeze 10
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from typing import Any

#: 文档类任务的增强（见模块 docstring 逐条理由）
DOC_AUGMENT: dict[str, Any] = {
    "mosaic": 0.0,
    "mixup": 0.0,
    "copy_paste": 0.0,
    "fliplr": 0.0,
    "flipud": 0.0,
    "degrees": 3.0,      # 允许轻微倾斜（扫描/拍照的真实误差）
    "translate": 0.05,
    "scale": 0.20,       # 允许纸张尺寸差异，但不要大到让字号失真
    "shear": 0.0,
    "perspective": 0.0,  # 拍照件可给 0.0005，见 --perspective
    "erasing": 0.0,      # 不要擦掉题号
    "hsv_h": 0.0,
    "hsv_s": 0.0,
    "hsv_v": 0.20,       # 影印深浅 / 曝光差异
    "auto_augment": None,
}

#: 单类别任务需要显式声明，否则 ultralytics 会按数据 yaml 的 names 猜
SINGLE_CLASS = True


def _check_env() -> Any:
    try:
        from ultralytics import YOLO
    except ImportError:
        print("缺 ultralytics：pip install ultralytics\n"
              "（云端 GPU 机器上装；本机不做训练）", file=sys.stderr)
        raise SystemExit(2)
    import ultralytics

    print(f"ultralytics {ultralytics.__version__}")
    try:
        import torch

        print(f"torch {torch.__version__}  cuda={torch.cuda.is_available()}")
        if torch.cuda.is_available():
            print(f"GPU: {torch.cuda.get_device_name(0)}  "
                  f"{torch.cuda.get_device_properties(0).total_memory / 2**30:.1f} GiB")
        else:
            print("★ 没有可用 GPU：CPU 训练这份数据要几十小时，不适合。")
    except ImportError:
        pass
    return YOLO


def _read_results_csv(path: str) -> dict[str, str]:
    if not os.path.isfile(path):
        return {}
    last: dict[str, str] = {}
    with open(path, "r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            last = row
    return last


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", required=True, help="build_dataset.py 产出的 data.yaml")
    ap.add_argument("--stage", choices=["a", "b"], default="a")
    ap.add_argument("--model", default="yolo11s.pt",
                    help="Stage A 给预训练权重名；Stage B 给上一步 best.pt 路径。"
                         "jz315 官方示例用 yolo26s.pt")
    ap.add_argument("--epochs", type=int, default=None)
    ap.add_argument("--imgsz", type=int, default=1280)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--device", default="0")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--lr0", type=float, default=None)
    ap.add_argument("--freeze", type=int, default=None,
                    help="冻结前 N 层（Stage B 常用 10）")
    ap.add_argument("--project", default="runs")
    ap.add_argument("--name", default=None)
    ap.add_argument("--perspective", type=float, default=0.0,
                    help="自有数据以手机拍照为主时给 0.0005")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    YOLO = _check_env()

    if not os.path.isfile(args.data):
        print(f"找不到 {args.data}", file=sys.stderr)
        return 1

    epochs = args.epochs if args.epochs is not None else (100 if args.stage == "a" else 40)
    lr0 = args.lr0 if args.lr0 is not None else (0.001 if args.stage == "a" else 0.0005)
    name = args.name or f"qdet_{args.stage}"

    aug = dict(DOC_AUGMENT)
    aug["perspective"] = args.perspective

    kw: dict[str, Any] = dict(
        data=args.data,
        epochs=epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        device=args.device,
        workers=args.workers,
        project=args.project,
        name=name,
        # ── 收敛策略 ──
        optimizer="AdamW",
        lr0=lr0,
        lrf=0.01,            # 末学习率 = lr0 * 0.01
        cos_lr=True,
        warmup_epochs=3.0,
        patience=20,         # 20 轮没有提升就停
        amp=True,            # 混精度，1280 输入下省一半显存
        # ── 数据 ──
        rect=False,          # 训练必须方形 letterbox；rect 只在推理用
        cache=False,         # 2094 张 1280 全缓存要 >15GB 内存，云端机器不一定有
        single_cls=SINGLE_CLASS,
        seed=0,
        deterministic=True,
        # ── 输出 ──
        plots=True,
        save_period=-1,
        exist_ok=True,
        val=True,
        **aug,
    )
    if args.freeze is not None:
        kw["freeze"] = args.freeze
    if args.resume:
        kw["resume"] = True

    print("\n训练参数：")
    for k in ("data", "epochs", "imgsz", "batch", "lr0", "freeze",
              "mosaic", "degrees", "perspective"):
        if k in kw:
            print(f"  {k:12s} = {kw[k]}")

    t0 = time.time()
    model = YOLO(args.model)
    model.train(**kw)
    cost = time.time() - t0

    # ── 结果 ──
    run_dir = os.path.join(args.project, name)
    res = _read_results_csv(os.path.join(run_dir, "results.csv"))
    print("\n=== 训练结束 ===")
    print(f"  用时 {cost / 60:.1f} 分钟（{cost / 3600:.2f} 小时）")
    if res:
        for key in ("metrics/mAP50(B)", "metrics/mAP50-95(B)",
                    "metrics/precision(B)", "metrics/recall(B)"):
            if key in res:
                print(f"  {key:26s} {res[key]}")
        print("  ★ mAP 只用来判断「训练有没有跑歪」。业务要看 "
              "evaluate.py 的召回率/误检率/边界误差。")
    print(f"  权重：{os.path.join(run_dir, 'weights', 'best.pt')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
