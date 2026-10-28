"""导出 ONNX 并实测 CPU 延迟。

★★ 为什么导出 ONNX，而不是直接用 .pt：

   我们的推理端是**单机 Windows + CPU**（和 rapidocr 同一个部署环境）。
   ultralytics 的 .pt 推理要拖 torch（约 2.5GB 依赖），而 ONNX Runtime
   只要 ~50MB。为了一个「框选页的预标注」功能在业务服务器上装 torch，
   不合适。

★ 不做 int8 量化：

   文档检测对**框边界**敏感。int8 量化掉的那点精度，表现在业务上就是
   「框的下边切掉了选项 A 那一行」——回归里发现不了，老师天天遇到。
   要多快就降 imgsz（1280 → 960），别动量化。

★ 这个脚本必须**在训练机上跑**（需要 ultralytics 导出），
  实测延迟也在同一台机器上测——不同 CPU 差异 3 倍以上，
  别人机器上的数字没有参考价值。

用法：

    python scripts/qdet/export_onnx.py --model runs/qdet_a/weights/best.pt --imgsz 1280
    python scripts/qdet/export_onnx.py --model best.onnx --bench-only   # 只测延迟
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import time


def bench(onnx_path: str, imgsz: int, threads: int, runs: int) -> None:
    """用 onnxruntime 跑 N 次，报均值 / p95 / 模型大小。"""
    try:
        import numpy as np
        import onnxruntime as ort
    except ImportError:
        print("缺 onnxruntime / numpy：pip install onnxruntime numpy",
              file=sys.stderr)
        return

    so = ort.SessionOptions()
    so.intra_op_num_threads = threads
    sess = ort.InferenceSession(onnx_path, so, providers=["CPUExecutionProvider"])
    inp = sess.get_inputs()[0]
    shape = [d if isinstance(d, int) else imgsz for d in inp.shape]
    if len(shape) == 4:
        shape[2] = shape[3] = imgsz
    x = np.random.rand(*shape).astype("float32")

    for _ in range(3):                       # 预热：首次包含内存分配与算子编译
        sess.run(None, {inp.name: x})

    ts: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        sess.run(None, {inp.name: x})
        ts.append((time.perf_counter() - t0) * 1000)

    ts.sort()
    p95 = ts[min(len(ts) - 1, int(len(ts) * 0.95))]
    size_mb = os.path.getsize(onnx_path) / 1024 / 1024
    print(f"  {os.path.basename(onnx_path)}  imgsz={imgsz}  threads={threads}")
    print(f"    延迟 均值 {statistics.mean(ts):.0f} ms  p95 {p95:.0f} ms  "
          f"（{runs} 次）")
    print(f"    体积 {size_mb:.1f} MB   输入 {shape}")
    print(f"    → 20 页一册约 {statistics.mean(ts) * 20 / 1000:.1f} 秒")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", required=True)
    ap.add_argument("--imgsz", type=int, default=1280)
    ap.add_argument("--opset", type=int, default=17)
    ap.add_argument("--threads", type=int, default=0,
                    help="0 = CPU 物理核数")
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--bench-only", action="store_true",
                    help="跳过导出，只测已有的 onnx")
    args = ap.parse_args()

    threads = args.threads or (os.cpu_count() or 4)
    onnx_path = args.model

    if not args.bench_only:
        try:
            from ultralytics import YOLO
        except ImportError:
            print("导出需要 ultralytics（在训练机上跑）", file=sys.stderr)
            return 2
        print(f"导出 {args.model} → ONNX（imgsz={args.imgsz}, opset={args.opset}）")
        model = YOLO(args.model)
        out = model.export(
            format="onnx",
            imgsz=args.imgsz,
            opset=args.opset,
            simplify=True,      # onnx-simplifier：去掉冗余算子，CPU 上能快 10-20%
            dynamic=False,      # 固定输入尺寸：动态轴会让 CPU 推理变慢且不稳
            half=False,         # CPU 不支持 fp16 加速
            nms=False,          # ★ NMS 留在 Python 侧，方便调阈值；见下
        )
        onnx_path = str(out)
        print(f"  → {onnx_path}")

    if not os.path.isfile(onnx_path):
        print(f"找不到 {onnx_path}", file=sys.stderr)
        return 1

    bench(onnx_path, args.imgsz, threads, args.runs)
    print("\n★ 把 onnx 放到业务服务器的模型目录，"
          "并配置 ingest.detector_model_path。\n"
          "  不要提交进 git 仓库（22–45MB 二进制，且公共数据训出的权重归属不清）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
