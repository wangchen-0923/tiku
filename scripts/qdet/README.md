# 云 GPU 训练题目区域检测模型 —— 运行手册（状态：暂缓）

> **状态：BLOCKED（2026-10-25）。** 云 GPU 租用产生额外成本，业务方决定暂不采纳。
> 本目录下 4 个脚本**保持可运行、不删除、不进运行时依赖**，作为"以后再评估"的备用方案。
> 触发重开的条件只有一个：**规则预标注（见 `docs/` 或 P0 实现）的召回跌到 0.85 以下**，
> 也就是"电子版能拿到的框已经不够用了，必须靠模型覆盖扫描件"。
>
> ★ 注意：本文档写的成本（8 元以内）只是机时单价，不含账号、存储、调试返工的实际开销；
> 我上一轮把它说成"几乎零成本"是**低估**了，暂缓是对的。

> 目标：产出 `qdet.onnx`，给导入流水线做「智能预标注」（机器先画框，老师只改错的）。
> 本文是**可执行手册**，不是调研报告。每一步都有可照抄的命令。

---

## 0. 结论先放这里

| 项 | 数值 |
|---|---|
| 租什么 | 单卡 RTX 4090 24G（AutoDL / 阿里云 gn7i 都行） |
| 训练数据 | jz315 的 2360 页（公共） + 自有卷子框选标注（可选） |
| Stage A 耗时 | 2094 张 · 100 epoch · imgsz1280 · batch8 → **1.5–2.5 小时** |
| Stage B 耗时 | 自有 300–800 页 · 40 epoch → **15–30 分钟** |
| 总成本 | 含调试约 3.5 机时 ≈ **8 元以内** |
| 交付物 | `best.onnx`（约 40MB）+ `data.yaml` + `results.csv` + 阈值结论 |
| 业务验收 | 召回 ≥ 0.95、误检 ≤ 0.15、上下边偏差 ≤ 15px |

**权重不进 git**（public 仓库 + 二进制 + 许可不清）。放业务服务器的模型目录，用配置指过去。

---

## 1. 为什么不用现成权重

调研过四个候选，全部不满足「单机 Windows + CPU」这个硬约束：

| 项目 | 为什么不能用 |
|---|---|
| AutoCut（DyHead+YOLO11） | 要 detectron2 + torch cu118，Windows 编译是灾难 |
| PaperCutter-VL | 整条 PaddleOCR-VL 链，依赖重 |
| jz315 | **只有数据集，没有权重** |
| TextIn exam-extract | 依赖云 API 凭证，非离线 |

所以是「**拿公共数据集自己训一次**」，不是「找一个模型接进来」。好在 YOLO 这条路很轻：
`pip install ultralytics` 就能跑，训练要 GPU，**推理只要 CPU**。

---

## 2. 前置条件（顺序不能倒）

```
P0 框选功能上线
   ↓  老师开始用，每次框选产出「页图 + 老师确认的框」
自有标注 ≥ 30 份卷子（≈ 600 页）
   ↓
Stage B 微调
```

**冷启动可以只做 Stage A**：公共数据训出来的模型在我们的卷子上估计 60–70% 的框可用，
仍然能省掉一半手画的工作量。但不要指望它「几乎不用改」——那要等 Stage B。

★ 这也是为什么 **P0 的框选页必须顺手把标注存下来**（页图 asset_id + 框坐标 + 是否被老师改过）：
事后再补，历史数据就没了。

---

## 3. 租机

**AutoDL**（最省事）：

- 镜像：`PyTorch 2.4.0 / Python 3.12 / CUDA 12.1`
- 机型：`RTX 4090 / 24GB`（单卡足够）
- 数据盘：`/root/autodl-tmp`（**数据集一定放这里**，系统盘只有 30G 会撑爆）
- 计费：按量约 1.5–2.2 元/小时，关机不收计算费

**阿里云**：`ecs.gn7i-c8g1.2xlarge`（A10 24G）也可以，但便宜机通常没现货。

---

## 4. 环境

```bash
pip install --upgrade pip
# torch 一般镜像自带，先确认
python -c "import torch;print(torch.__version__, torch.cuda.is_available())"

pip install ultralytics pillow pyyaml
# 导出走 simplify 时需要
pip install onnx onnxslim onnxruntime
```

确认能加载模型（`yolo26s.pt` 是 jz315 官方示例用的，`yolo11s.pt` 更通用，两者都行）：

```bash
python -c "from ultralytics import YOLO; m=YOLO('yolo11s.pt'); print(m.info())"
```

---

## 5. 数据上传

**不要**零散传 2360 个文件（慢且容易断）。先打包：

```bash
# 本地
wget https://github.com/jz315/chinese-exam-question-regions/releases/download/v0.3.0/chinese-exam-question-regions-v0.3.zip
tar -cf jz315.tar chinese-exam-question-regions-v0.3
```

传到 `/root/autodl-tmp/` 后解压：

```bash
cd /root/autodl-tmp && tar -xf jz315.tar && du -sh chinese-exam-question-regions-v0.3
```

预期 `images/ labels/ annotations/ manifest.json dataset.yaml` 齐全。
**先看一眼 manifest.json 的顶层键** —— 划分信息从哪里读，`build_dataset.py` 会打印出来供核对。

---

## 6. 构建数据集

把本目录三个脚本传到服务器（`/root/autodl-tmp/qdet/`），然后：

```bash
cd /root/autodl-tmp
# 只用公共数据（冷启动）
python qdet/build_dataset.py \
    --jz315 chinese-exam-question-regions-v0.3 \
    --out   /root/autodl-tmp/ds_a

# 公共 + 自有（Stage B）
python qdet/build_dataset.py \
    --jz315 chinese-exam-question-regions-v0.3 \
    --own   /root/autodl-tmp/own_crops.jsonl \
    --out   /root/autodl-tmp/ds_b
```

跑完看输出的统计表：

```
train  页 2094  框 11000  负样本  120
val    页  130  框   700  负样本    8
test   页  136  框   730  负样本    6
丢弃 {'too_small': 31, 'duplicate': 12}
```

**要盯的两个数**：

- `负样本`（无框页）必须 > 0。答案页、封面这类「整页没题」的样本是防空检的，
  删掉它们模型会把页眉标题也框出来。
- `丢弃 too_small` 不应超过框数的 2%。超了说明标注时框太小（比如只框了题号）。

---

## 7. 训练

### Stage A：公共数据

```bash
cd /root/autodl-tmp
tmux new -s qdet        # ★ 用 tmux，SSH 断了训练不中断
python qdet/train.py --stage a \
    --data /root/autodl-tmp/ds_a/data.yaml \
    --model yolo11s.pt \
    --epochs 100 --imgsz 1280 --batch 8
```

**第一个 epoch 跑完就去读日志里的 `it/s`，用这个算总时间，别信任何估算**：

```
总时长(小时) ≈ (页面数 / batch) / it_per_s * epochs / 3600
例：(2094/8) / 4 * 100 / 3600 ≈ 1.8 小时
```

`it/s` < 2 → 把 `--imgsz` 降到 960 重跑（快 2 倍，精度只掉 1 个点左右）。
`CUDA out of memory` → `--batch 4`（4090 24G 上 1280/batch8 是安全线，16 会爆）。

### Stage B：自有卷子微调

```bash
python qdet/train.py --stage b \
    --data  /root/autodl-tmp/ds_b/data.yaml \
    --model runs/qdet_a/weights/best.pt \
    --epochs 40 --imgsz 1280 --batch 8 \
    --lr0 0.0005 --freeze 10
```

`--freeze 10` 冻结 backbone 前 10 层：自有数据少，冻住底层特征能防过拟合。
如果自有数据超过 2000 页，去掉 `--freeze`。

### 增强为什么全关（不用调，照抄即可）

| 参数 | 值 | 理由 |
|---|---|---|
| `mosaic` | 0.0 | 4 张卷子拼一张 → 造出「半道题」假样本 |
| `mixup` / `copy_paste` | 0.0 | 同上，物理上不存在的卷面 |
| `fliplr` / `flipud` | 0.0 | 试卷不镜像、不倒置 |
| `degrees` | 3.0 | 扫描件最多 1–2° 倾斜；给 90 会让横排变竖排 |
| `erasing` | 0.0 | 随机擦除可能正好擦掉题号 |
| `hsv_h` / `hsv_s` | 0.0 | 扫描件没有色相变化，纯噪声 |
| `hsv_v` | 0.2 | 影印深浅 / 曝光差异是真实存在的，保留 |
| `scale` | 0.2 | 允许纸张尺寸差异，但不要大到字号失真 |

这八个参数由**卷面的物理约束**决定，不是调出来的。

---

## 8. 评估（→ 上线阈值）

```bash
python qdet/evaluate.py \
    --model runs/qdet_a/weights/best.pt \
    --data  /root/autodl-tmp/ds_a/data.yaml \
    --split val --imgsz 1280
```

输出一张阈值扫描表，**这张表才是上线参数**：

```
 conf   召回    精确    误检率  可用率  上边差  下边差
 ----------------------------------------------------------
 0.05   0.981   0.842   0.158   0.902     6.2     8.1
 0.10   0.972   0.901   0.099   0.911     6.0     7.8
 0.15   0.964   0.933   0.067   0.918     5.9     7.6
 0.20   0.951   0.951   0.049   0.920     5.8     7.5
 0.25   0.933   0.961   0.039   0.921     5.8     7.4
```

（上面的数字是**示例**，实际以你自己跑出来的为准。）

选择规则：**召回 ≥ 0.95 的前提下取误检最小** → 这里选 `conf=0.20`。

为什么不用 mAP 验收：mAP50=0.92 完全可能是「召回 0.80 + 误检很少」。
但漏检要老师自己补框（中断流程），误检只要点一下删除 —— 代价完全不对称。
所以策略是**宁可多检**：conf 取 0.2 而不是 0.4，多出来的框后面用规则过滤
（框内行数 < 2 或字数 < 8 → 丢掉，基本就是页眉页码）。

---

## 9. 导出 ONNX + 实测 CPU 延迟

```bash
python qdet/export_onnx.py --model runs/qdet_a/weights/best.pt --imgsz 1280
```

输出：

```
best.onnx  imgsz=1280  threads=16
  延迟 均值 XXX ms  p95 XXX ms
  体积 39.9 MB
  → 20 页一册约 X.X 秒
```

### ★ 关于 CPU 速度的实测预期（纠正一个常见乐观估计）

| 配置 | CPU 单页延迟 | 20 页一册 |
|---|---|---|
| yolov8**n** @ 640 | 30–60 ms | 1–2 s |
| yolov8**s** @ 960 | 0.20–0.40 s | 4–8 s |
| yolov8**s** @ **1280** | **0.35–0.80 s** | **7–16 s** |

1280 是 640 的 4 倍像素，不要按 640 的数字估。
**结论：预标注必须异步做、且结果缓存在 `IngestPage.detector_boxes` 里**，
不能每次打开框选页都重跑一遍。

如果 0.8s/页 不可接受，把 `--imgsz` 改 960 重训（精度掉约 1 点，速度翻倍），
**不要做 int8 量化** —— 量化掉的边界精度会表现成「框下边切掉选项 A 那一行」。

---

## 10. 回传与集成

### 文件放哪

```
业务服务器
  .zf-storage/models/qdet_v1.onnx     ← 不进 git（.gitignore 已有 .zf-storage）
```

`scripts/verify_repo_hygiene.py` 会拦 `.zf-storage`，别想着塞进仓库。
推代码前记得跑它。

### 配置键（P2 加进 `server/apps/common/config.py`）

```python
"ingest.detector_enabled": True,
"ingest.detector_model_path": "",   # 空 = 未部署，前端隐藏「智能预标注」
"ingest.detector_conf": 0.20,       # evaluate.py 选出来的工作点
"ingest.detector_min_lines": 2,     # 框内行数少于此 → 判为页眉页码，丢弃
"ingest.detector_min_chars": 8,
```

### 接口形态（P2 建 `server/apps/ingest/detector.py`）

```python
def model_ready() -> bool:
    """模型文件在不在。★ 前端据此决定「智能预标注」按钮是否可用，
    而不是让老师点了才失败。"""

def detect_boxes(image_bytes: bytes, *, conf: float | None = None
                 ) -> list[dict]:
    """返回 [{"x0","y0","x1","y1","score"}]，坐标是**页图像素**。

    契约：
      · 模型未部署 → 返回 []（降级为纯手动），但日志 WARNING 一条
      · 单页推理失败 → 返回 []，不抛异常（不能因为预标注挂掉整页）
      · 不做任何业务过滤（那属于 pipeline 的事）
    """
```

拿到的框直接喂 `POST /ingest/batches/{id}/crop/`，老师看到的就是「已经画好、只需微调」的页面。

---

## 11. 踩坑清单

| # | 坑 | 症状 | 处理 |
|---|---|---|---|
| 1 | 数据集放系统盘 | 跑到一半 `No space left` | 全放 `/root/autodl-tmp` |
| 2 | 按页随机划分 | val mAP 虚高 10+ 点，上线崩 | `build_dataset.py` 已按整卷分组，别自己改 |
| 3 | 忘了关 mosaic | 框学不到上/下边界 | `DOC_AUGMENT` 已固定，别覆盖 |
| 4 | val 指到 train | mAP ≈ 0.99 | 训练日志里 `val` 路径要核对 |
| 5 | batch 16 @1280 | `CUDA out of memory` | 降到 8 或 4 |
| 6 | 删掉空标签页 | 页眉页脚被框成题 | 负样本必须留 |
| 7 | 归一化用错尺寸 | loss 不收敛 / 框位置全错 | 页图就是原图，尺寸来自同一张图 |
| 8 | SSH 断线训练停 | 白跑 | `tmux new -s qdet` |
| 9 | 直接把 .pt 上传生产 | 生产机要装 torch（2.5GB） | 导 onnx |
| 10 | 权重提交进 git | public 仓库永久留痕 | 放 `.zf-storage/models/` |

---

## 12. 目录内容

| 文件 | 作用 |
|---|---|
| `build_dataset.py` | 合并公共 + 自有标注，按整卷划分，校验标签，产出 `data.yaml` |
| `train.py` | 两阶段训练，文档类增强已固化 |
| `evaluate.py` | 业务指标（召回/误检/边界偏差/可用率）+ 阈值扫描 → 上线参数 |
| `export_onnx.py` | 导 ONNX + 实测 CPU 延迟 + 体积 |
| `README.md` | 本文 |

脚本已在项目解释器下做过语法校验（`python -m py_compile`），
但**未做端到端实跑**（本机没有 ultralytics 与数据集）。
首次跑通以第 6 步的统计表核对为准；`manifest.json` 字段名若与预期不符，
`build_dataset.py` 会打印顶层键，按提示改 `_splits_from_manifest()` 即可。
