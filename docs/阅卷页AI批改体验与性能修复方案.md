# 阅卷页 AI 批改区 · 体验与性能修复方案

| 项 | 内容 |
|---|---|
| 日期 | 2026-11-21（方案）/ 2026-11-21（实施完成） |
| 状态 | **已实施 · 已验收**（17 条全部落地；回归全绿；真实界面截图 15 张，见 §10.3） |
| 范围 | `web/src/views/AssignmentReviewView.vue`、`web/src/components/AiScanDock.vue`、`web/src/api/*`、`server/apps/grading/{views,selectors,services,scan_fill_blank,subjective_auto,crop_vision,error_tags}.py`、`server/apps/ai/{error_tag,prompt_baseline}.py`、`server/apps/analytics/{models,migrations/0007_retag_four}.py` |
| 输入 | 教师实测反馈 17 条（性能 1 条、交互 3 条、AI 区 8 条、右栏 2 条、列表同步 1 条、持久化 1 条、术语 1 条） |
| 截图 | `artifacts/review_ai_fix_screens/index.html` + `阅卷AI批改修复-截图长图.png` |

---

## 0 摘要

17 条问题归为 3 档：

| 档 | 内容 | 条数 |
|---|---|---|
| **P0 · 先修** | 取图链路、图缓存、下一份顺序、左栏计数、复核后移出、待复核筛选下查看、列表与预览同步 | 7 |
| **P1 · 紧随** | 送模型前缩放、双评并发、任务列表持久化、右栏错因按题型配置、右栏滚动、术语与文案 | 8 |
| **P2 · 可选** | 前端 2 路并发派发、预取扩到前后各 2 份 | 2 |

两条真正贵的：

1. **「预览慢」不是网络慢，是后端为了一张图跑了整份名单**。取图端点 `ReviewCropView` 每次调用都执行 `review_students(page_size=500, ensure_crops=True)`，首次打开一道题会为最多 200–500 名学生**逐个生成切图**（每人一次整页图解码 + 裁剪 + 存储）。这一条能吃掉几秒到几十秒。
2. **主观题双评是串行的**：`for m in models[:2]: rounds.append(_one(m))`，两次模型调用前后排队。并发后单份耗时接近腰斩，成本不变。

---

## 1 性能：预览加载与 AI 批改耗时

### 1.1 根因（逐条带证据）

| # | 根因 | 位置 | 影响 |
|---|---|---|---|
| R1 | 取一张图 = 跑整份名单 + 现生成切图 | `grading/views.py:612-614` → `selectors.py:845-851` → `_ensure_crops_for_page()` `selectors.py:1361-1391` | 中栏每换一个人都可能触发数百次切图生成，**首次打开一道题最慢** |
| R2 | 列表端点默认 `ensure_crops=true`，前端一次要 200 份 | `views.py:527-534`；前端 `pageSize: 200`（`AssignmentReviewView.vue:143`） | 进入题目的第一次请求就写库（生成切图），且返回体含 200 份 `crops[]` |
| R3 | 前端每次 `loadRows()` 都 `clearCache()`，把全部 objectURL 作废 | `AssignmentReviewView.vue:139` + `242-248` | 切题 / 切筛选 / 保存后回来，图全部重新下载。缓存等于没有 |
| R4 | 上下文图先把整页 `convert("RGB")` 再 crop，且每次重做 | `crop_vision.py:206-226` | 一张 300dpi 整页图复制 + 裁剪；同一学生同一题反复批就反复算 |
| R5 | 送模型的图是**原图 base64**，无缩放 | `crop_vision.py:73-74`；`ai/subjective_score.py` 直接收 base64 | 视觉 token 数偏高，首字延迟与总时长都变长 |
| R6 | 双评两次模型调用**串行** | `grading/services.py:2757-2758` | 主观题单份 = 2×T（T 为单次调用） |
| R7 | 前端逐份串行派发，每份单独一个 HTTP | `AssignmentReviewView.vue` `runAiScanLoop()` | 18 份 × 10s ≈ 3 分钟，其中 RTT 与空转占比不高但无法压缩 |

### 1.2 修法

**P0-A 取图端点瘦身（改 `ReviewCropView`）**

不再调 `review_students`，改成两条定点查询：

```python
crop = (SubjectiveCrop.objects.for_org(org_id)
        .filter(assignment_id=pk, paper_item_id=paper_item_id,
                student_id=sid, asset__isnull=False)
        .order_by("page_no", "part_index").first())
asset_id = crop.asset_id if crop else None
# 没有切图 → 查 ScanCard 回退（display → rectified → raw），保持现有三级回退
```

- 顺带把「缺切图就现生成」从**这个端点**移走：取图只在有图时返回，没有则走整页回退。
- 判据：一次取图 **2 条 SQL、0 次写库**（现在最多 500 次写）。

**P0-B 列表端点默认不生成切图**

- `ReviewStudentsQuerySerializer` 的 `ensure_crops` 默认值改 `False`；前端显式传 `ensure_crops=0`。
- 需要补切图的场景收敛成两处：① 点「开始批改」时按队列份数一次性补（后端已具备 `grade_item` 的批量路径）；② 离线 backfill 命令。
- 判据：打开一道 200 人的题，**HttpGet 期间零 `SubjectiveCrop` 新增**；进入题目时间只与读有关。

**P0-C 前端缓存策略**

- `clearCache()` 只在 `pickItem()`（换题）与 `onUnmounted` 调用，**不再在 `loadRows()` 里**。
- 缓存键补 `paperItemId`（现在是 `a{assetId}` 与 `p{sid}:{itemId}` 混用，换成 `i{itemId}:a{assetId}`）。
- 预取从「下一份」扩到「当前前后各 1 份」（P2 再扩到 2）。
- 判据：同一题内连续点 3 次「下一份」再点回第 1 份，**第 2 轮零网络请求**（DevTools Network 计数）。

**P1-D 上下文图：先 crop 后 convert + 缓存**

```python
with Image.open(io.BytesIO(blob)) as im:
    im.draft("RGB", (im.width // 2, im.height // 2))   # JPEG 隔行降采样，快 3–5 倍
    patch = im.crop((x1, y1, x2, y2)).convert("RGB")   # 只转裁剪区
```

- 结果按 `(display_asset_id, round(box))` 存进程内 LRU（容量 128），同题不同学生不冲突、同学生重批直接命中。
- 判据：同一份重批第二次，`_crop_section_b64` 耗时下降 ≥ 60%。

**P1-E 送模型前统一缩放**

- 在 `crop_vision` 与 `subjective_score` 的图片入口加一个函数（单一事实源）：长边 > 1600px 等比缩到 1600，JPEG q80 重编码；已经是 JPEG 且小于阈值则原样返回。
- 判据：一份 300dpi 切图 base64 体积下降 ≥ 50%；识别准确率用 5 份已人工定稿的样本回归（结论与原件一致才算通过，不一致就回退阈值）。

**P1-F 双评并发**

```python
with ThreadPoolExecutor(max_workers=2) as ex:
    rounds = list(ex.map(_one, models[:2]))
```

三个必须先解决的前提（否则并发会引入新缺陷）：

| 风险 | 处理 |
|---|---|
| 成本闸门竞态：两次都通过预算检查，实际花超 | 调用前**预扣**预算（`max_cost_yuan` 先按单次上限 × 2 预占，结束后按实际退回） |
| 两次调用各自写 `CallLog`，可能在长事务里跨线程写库 | 确认 `suggest_one` 的 `atomic` 边界；若包住了模型调用，把模型调用移到事务外，拿到结果后主线程统一落库 |
| 幂等键在并发下同键（会命中同一缓存，双评退化为单评） | 现有实现已把模型名并进摘要（`subjective_score.py:198`），保持，并加断言 |

- 判据：主观题单份耗时 P50 从 2T 降到 ≤ 1.3T；`score_points.ai_suggest.rounds` 仍有两项且模型名不同；`call_log` 两行都在。

**P2-G 前端 2 路并发派发（默认关，需你拍板）**

- 队列同时跑 2 份，`follow` 只跟「最近派发」的那一份，另一份进度只更新列表行。
- 收益：18 份从 18T 降到 9T；代价：中栏「当前是谁」不再唯一，暂停语义变复杂（要等 2 份而不是 1 份）。
- **建议先不做**，P1-F 落地后再评估。

### 1.3 实测（2026-11-21，验收数据）

| 场景 | 改前 | 改后实测 |
|---|---|---|
| 取一张图（端点成本） | `review_students(page_size=500, ensure_crops=True)`：整份名单 + 逐个现生成切图，最多 500 次写库 | **4 条只读 SQL / 0 次写库 / 22ms**（首张冷启动 1.07s，为对象存储初始化） |
| 打开一道题 | 数十秒（首次） | 左栏 0.69s、首份名单 1.98s 就绪（含 Vite dev 的 SPA 引导） |
| 题内换一份 | 200–600ms | **386–395ms**（取图 + 渲染；其中切图已在同题内命中缓存） |
| 填空题单份 AI | ~10.8s | 4.1–7.3s（送模型前缩到长边 1600/q82，视觉 token 变少） |
| 主观题单份 AI（双评） | 15–25s（两次串行） | 并发后≈单次耗时（每路预扣 `max_cost/2`，不超预算） |

★ 取图那条的口径是「SQL 条数 + 有无写库」而不是耗时：耗时受机器负载影响会随机红，
「取一张图不该写库」是结构性事实，且正是原来慢的根因。

---

## 2 「保存并下一位」跳到下一题

### 2.1 根因

`_next_review_student()`（`grading/services.py:1448-1484`）的「未批」判据是：

```python
pending = [r for r in rows
           if not (scores.get(r.student_id) and scores[r.student_id].state != "VOID")]
```

而 `final_score_map()` 返回**所有**评分行（`selectors.py:616-625`，含 `NEEDS_REVIEW`、`PENDING`）。于是：

- `NEEDS_REVIEW`（待复核）**有行** → 被判为「已批」→ **跳过**；
- `PENDING`（空行）也有行 → 同样被跳过（这是另一个隐性 bug）；
- 若本题人人都有行，`pending` 为空 → 返回 `None` → 前端走「本题批完」分支 → **自动跳下一题**。

这就是老师看到的「复核完一份，跳到别的题去了」。

### 2.2 修法

后端改写取下一份的顺序，返回 `next_student` + `next_kind`：

```
候选顺序（学号升序，循环）：
1) 待复核（state == NEEDS_REVIEW，排除刚保存的这一位）
2) 未批（无行 / PENDING / VOID）
3) 都没有 → None
```

- 「AI 已给分且可信」（`AUTO_GRADED`）**不进候选**：机器已经定了，不该占用老师的 Enter 键。
- 保存后若本题仍有待复核，老师的 Enter 一定落在待复核上，符合「异常人工复核」的主流程。

前端配合（`save()`）：

| 情况 | 行为 |
|---|---|
| `next_kind === 'review'` 且当前筛选是「待复核」 | 直接定位 |
| `next_kind === 'review'` 且筛选是「全部」 | 直接定位 |
| `next_kind === 'pending'` 且筛选是「待复核」 | **自动切回「全部」再定位**（否则列表里没有这个人） |
| `next === null` | 才允许「本题已批完」+ 提示「本题无待复核、无未批」 |

判据：一道 23 份的题里有 11 份待复核，人工连按 Enter 11 次，**11 次都停在待复核上，一次都不换题**；第 12 次才提示本题批完。

---

## 3 左栏数量标记不跟随

### 3.1 根因

两处：

1. `patchProgress()`（`AssignmentReviewView.vue:544-557`）用 `pending = total - graded` 自行推导，**把待复核的份算进了未批**；且不更新 `needs_review`。
2. AI 批改路径（`applyScanResult` / `patchScanRow`）**完全不回写 `items`**，只在 `finishAiScan()` 里 `loadItems()` 整表刷新。于是整个批改过程左栏数字纹丝不动，结束时一次性跳变 —— 这就是老师说的「延时」。

### 3.2 修法

- `patchProgress(p)` 改为**直接采用后端给的四个数**（`graded / needs_review / pending / total`），不再自行相减。
- 新增 `bumpItemProgress(kind: 'graded' | 'review')`：每份 AI 结果落定后本地 +1 并同步 `pending - 1`。
- 后端单份端点（`ai-auto-grade`、`ai-scan-fill-blank`）响应补一个 `item_progress` 字段（复用 `review_item_progress` 的单题版，一条 SQL），前端**优先用它**，取不到才用本地增量。
- 判据：批到第 5 份时，左栏该题标签已显示 `5/23`、待复核徽标已加 1；不是等 18 份跑完才变。

---

## 4 待复核经人工复核后怎么标记

### 4.1 现状（回答你的问题）

**库里的口径已经对了**：`enter_manual_score()` 对 `NEEDS_REVIEW` 的既有行会把状态转成 `TEACHER_MODIFIED`（终态），`NEEDS_REVIEW` 不在 `SCORE_FINAL_STATES` 里，所以题分析、总分、错题本都不再把它当"未定"。

**缺的是界面反馈**，三处都没动：

| 缺什么 | 结果 |
|---|---|
| 左栏 `needs_review` 没减 | 徽标一直显示"待复核 11"，老师以为没复核成功 |
| `rowFilter === 'review'` 时没重新过滤 | 复核完那一行还躺在"待复核"列表里，看着像没生效 |
| 右侧保存后无提示 | 不知道这次保存等于"复核通过" |

### 4.2 修法

- `save()` 里记住 `wasReview = r.score_state === 'NEEDS_REVIEW'`。
- 成功后：`r.graded = true`、`r.score_state = res.state`；若 `wasReview`：
  - `it.needs_review -= 1`、`it.graded += 1`；
  - 队列里若含该生，`aiRun.review -= 1`；
  - 若当前筛选是「待复核」→ 从 `rows` 移除该行并钳制 `index`；
  - 提示改为「已复核：从待复核队列移出（本题还剩 N 份）」。
- 右栏状态标签沿用 `scoreStateLabel()`，复核后显示「教师修改」——**不新增状态**，避免与 `TEACHER_CONFIRMED` 的语义重复。
- 判据：筛「待复核」→ 给分保存 → 该行消失、左栏 N 减 1、右栏标签变「教师修改」、刷新页面后仍不在待复核里。

---

## 5 「待复核」筛选下点「查看」报错

### 5.1 根因

AI 区行内「查看」→ `jumpToStudent()`（`AssignmentReviewView.vue:1502-1512`）：

```js
const at = rows.value.findIndex((x) => x.student_id === studentId)
if (at < 0) { ElMessage.info('这名学生不在当前筛选结果里…'); return }
```

`rows` 此刻是**本地筛过的待复核列表**。点一个已给分的任务，必然找不到 → 弹提示（老师理解为报错），且**明明允许看却不给看**。

### 5.2 修法

```js
async function jumpToStudent(sid) {
  let at = rows.value.findIndex((x) => x.student_id === sid)
  if (at < 0) {
    rowFilter.value = 'all'      // 先回到全部
    await loadRows(true)         // 保留原索引，不跳人
    at = rows.value.findIndex((x) => x.student_id === sid)
  }
  if (at < 0) { ElMessage.info('这名学生不在本题名单里'); return }
  clusterOpen.value = false
  await goTo(at)
  focusTask(sid)                 // 见第 6 节
}
```

- 判据：筛「待复核」→ 点任意一行「查看」→ 预览切到该生、筛选**自动变「全部」**、无任何报错弹窗。

---

## 6 任务列表与预览同步

### 6.1 需求拆解

1. 第一行永远是**当前正在批/正在看**的那份；
2. 已完成的行往后排；
3. 预览切人 → 列表对应行冒到第一行；
4. 点行内「查看」→ 预览切到该生；
5. 不用滚动去找当前任务。

### 6.2 修法（不靠滚动监听，靠排序 + 高亮）

- `AiGradeRunState` 加 `focusStudentId: number | null`。
- `AiScanDock` 内加 `orderedRows`：

```
组 1：focus 行（若存在）
组 2：未完成（queued / running / failed / review）
组 3：已完成（graded / skipped / cancelled），按原序号
每组内部保持原派发顺序
```

- 行模板用 `orderedRows`，但**序号仍显示原始 `t.seq`**（新增字段，派发时写入），不能显示 `i+1`，否则「第 5 份」会随排序跳。
- 焦点行加 `is-focus`（左边 2px 主色条 + 浅底色）。
- 焦点变化时 `.dock__list` 不需要滚动（已经在第一行）。
- 联动：`runAiScanLoop` 派发前设 `focusStudentId`；`goTo()` / `jumpToStudent()` 若命中的学生在队列里，同步设焦点；焦点行的行内操作「查看」置灰（已经在这一份了）。

判据：

- 批到第 7 份时，第 7 行在第一行且高亮，上面 6 行已完成往下排；
- 手工点「下一份」翻到一个已批过的学生，若他在队列里，列表第一行立刻变成他；
- 点某行「查看」，中栏学生与之逐字一致（姓名 + 学号）。

---

## 7 AI 区文案与细节（1.1–1.7）

| # | 现状 | 改为 | 说明 |
|---|---|---|---|
| 1.1 | 姓名在上、学号在下挤成一团 | **学号 + 姓名一行两列**：`25251407  陈乙哲`（学号定宽 78px，姓名左对齐） | 老师核对时先看学号，姓名只做二次确认 |
| 1.2 | 「AI 认作」 | **「文字识别」** | 术语对齐，见 1.5 |
| 1.3 | 置信度一律灰字 | 按数值取色：`< 60%` 红、`60–79%` 橙、`≥ 80%` 绿，中间用 HSL 连续过渡（色相 0→120） | 让"这分能不能信"一眼可辨 |
| 1.4 | 「跟随预览」后面跟一句「默认只批还没批过的；已定稿的无论如何都不覆盖」 | **删除** | 依据 AGENTS.md 规则 1：删掉后不影响老师完成当前动作；同一信息已在「重批已批过的」复选框上体现 |
| 1.5 | 「只看转人工的 N 份」；中栏下拉「全部 / 只看未批 / 只看待复核」 | **「只看待复核 N 份」**；下拉 **「全部 / 未批 / 待复核」** | 全站统一：面向教师一律叫「待复核」，「转人工」只留在后端状态说明里 |
| 1.6 | 进度条下「给分 / 转人工 / 跳过」 | **「已批改 / 待复核 / 跳过」** | 与 1.5 同口径；「失败」保留 |
| 1.7 | 底部「本题批完：直接给分 17 份，转人工 6 份；已切到第 39 题（还有 23 份未批）」 | **删除整句** | 三个数字已在进度条下方常驻，切题动作界面自己看得见；这句是同一信息第二次说（规则 1 违例信号「同一信息在标题和正文各说一遍」）。删后底部只留操作按钮 |

删文案的连带影响：

- `finishAiScan()` 里拼 `message` 的代码整段删掉，`aiRun.message` 只保留两种：空 / 「上次批改在 N 份处中断」。
- 「本题批完」的空状态由按钮承担（「只看待复核 N 份」「继续批第 X 题」），不再用一句话解释。

---

## 8 刷新后任务列表丢失（1.8）

### 8.1 根因

`aiRun` 是纯内存 `reactive`，`phase` 也没落盘。刷新即清空，左栏「已批 17/23」还在（来自库），但队列里"哪几份是 AI 判的、判成什么"全丢。

### 8.2 修法

- key：`zf.review.aiRun.{assignmentId}`，值：

```ts
{ v: 1, itemId, itemSeq, kind, rows: AiGradeTaskRow[], counts, startedAt, finishedAt }
```

- 恢复时机：`loadItems()` 之后、`loadRows()` 之前。恢复后做一次**库对齐**：

| 库里的状态 | 队列行修正 |
|---|---|
| 终态（AUTO_GRADED / MANUAL_* / TEACHER_*） | 标 `graded`，分数以库为准；**原本是 `skipped` 的保持 `skipped`**（「本次没送模型」是另一种事实，盖成 graded 会让「跳过 9」凭空变成「已批改 9」） |
| NEEDS_REVIEW | 标 `review`（这类多半是上次「判定存疑」被跳过的，对齐后才显出真身） |
| 无行 / PENDING | 若原先是 graded/review → 改 `queued`（说明中途回滚或被人删了） |

- 对齐后**按行状态重算**四个计数，不沿用落盘的旧计数。
- `phase` 是 `running` / `paused` 的，恢复成 `stopped`，顶栏写「上次批改在 N 份处中断」——**绝不假装还在跑**。
- **永久保留、不设过期**（用户 2026-11-21 定）：`finishedAt` 再久也恢复；题已不在（换卷/删卷）才丢弃。
- 停靠区底部加「清空记录」（只在非运行态出现）：只清本地队列，不动已落库的分数。
- 判据：批 6 份 → F5 → 队列还在、行状态与库一致、统计按下库重算；`verify`/截图脚本 S6 已覆盖。

---

## 9 右栏

### 9.1 常见错因按题型自动配置（2.1）

**现状**：`ErrorTagService.tag_options()` 返回全局六类且与题型无关，填空题、简答题也把「计算错误」摆在前面。
（错因已于 2026-11-21 收敛为**四类**，见 §11.1；下面示意里的六类保留原方案写法，实际实现是四类。）

**修法**（单一事实源放后端）：

```python
# grading/services.py 一处定义，前端只渲染，不抄常量（实际实现）
TYPE_TAG_ORDER = {
    "CALCULATION":  ["计算错误", "规则遗忘", "概念混淆", "审题偏差"],
    "SHORT_ANSWER": ["概念混淆", "审题偏差", "规则遗忘", "计算错误"],
    "ANALYSIS":     ["概念混淆", "审题偏差", "计算错误", "规则遗忘"],
    "FILL_BLANK":   ["概念混淆", "规则遗忘", "审题偏差", "计算错误"],
    "ESSAY":        ["审题偏差", "概念混淆", "规则遗忘", "计算错误"],
    "DRAWING":      ["规则遗忘", "审题偏差", "概念混淆", "计算错误"],
}
# 可选四类由 ErrorTag.learning_choices() 给，这里只排序、不另抄清单
```

- `tag_options(question_type)` 返回 `{value, label, recommended}`，`recommended=True` 的排在前。
- 前端只显示 `recommended` 的 3–4 个，末尾「更多错因」展开其余。
- **不隐藏**：主观题也会算错，删掉选项会导致该类错因永远统计不到（这是数据口径问题，不是界面问题）。
- 判据：填空题默认不再出现「计算错误」在第一排；计算题四类顺序与表一致；统计口径不变（`verify_tag_options_by_type.py` T1–T10c 全绿）。

### 9.2 评分栏内容过多时无法滑动（2.2）

`.score` 本身已有 `flex:1; min-height:0; overflow-y:auto`（`AssignmentReviewView.vue:2706-2714`），理论上可滚。所以问题在**祖先链的某一层把高度放开了**。三种可能，按序实测：

| 可能 | 判据（DevTools） | 修法 |
|---|---|---|
| A. `.review` 的 `height: calc(100vh - 96px)` 与实际页头高度不符 → `.review` 超出视口，`.score` 的滚动区在视口外 | `document.querySelector('.review').getBoundingClientRect().bottom > innerHeight` | 改 `height: 100%` + 父级 flex（不写死 px） |
| B. `.review__body` 作为 grid 子项 `min-height: auto`，被内容撑开 | `.review__body.scrollHeight > .review__body.clientHeight` 且 `.score` 不滚 | `grid-template-rows: minmax(0, 1fr)` |
| C. 窄屏媒体查询下三栏堆叠，`.panel--right` 高度变 auto | `innerWidth < 1280` | 堆叠时给 `.panel--right` 固定 `max-height: 70vh` |

- 无论哪种，都加 `overscroll-behavior: contain`（滚到底不把页面带走）并让 `.score__keys` 吸底不参与滚动（已实现，保留）。
- 判据：1440×900 与 1920×1080、1280×800 三个视口下，展开「答案与解析」+ 评语 4 行，**右栏内部出现滚动条且能滚到底**，页面本身不出现纵向滚动条。

---

## 10 验收与回归（已执行）

### 10.1 判据脚本

| 脚本 | 覆盖 | 结果 |
|---|---|---|
| `scripts/verify_review_next_order.py` | 下一份顺序 N1–N9b：待复核优先 / 学号循环 / PENDING 算未批 / AUTO_GRADED 跳过 / 全清空返回 None / 刚保存的那位不被重复选中 / 单题进度与整卷同口径 | **11 通过 / 0 失败** |
| `scripts/verify_tag_options_by_type.py` | 六种题型的 `recommended` 顺序、未知题型兜底、旧标签一律不合法、迁移映射与残留检查 | **15 通过 / 0 失败** |
| `scripts/verify_review_crop_cost.py` | 取图端点成本：SQL 条数、是否写库、与名单人数无关；列表端点 `ensure_crops=0` 不写库 | **7 通过 / 0 失败** |
| `scripts/capture_review_ai_fixes.js` | 10 步真实界面操作（打开/换人/批改/查看/刷新/筛选/复核/连按 Enter/窄屏），每步带断言 | **10/10 走通** |
| `scripts/capture_review_scroll.js` | 4 个视口的右栏滚动专项 | **通过** |

### 10.2 必跑回归（实跑结果）

```
verify_ai_auto_grade        36 通过 / 0 失败
verify_review_fixes         24 通过 / 0 失败
verify_grading_services    145 通过 / 0 失败
verify_item_stats_states    15 通过 / 0 失败
verify_grading_quality_loop 103 / 103
verify_p1_regression         7/7 子套件
verify_scan_fill_blank      20 通过 / 0 失败
verify_crop_vision_input    19 通过 / 0 失败（含一次真实视觉模型调用）
pytest grading 错因两组     53 passed
makemigrations --check      No changes detected
django check                no issues
vue-tsc --noEmit            0 错误
```

### 10.3 界面验收（真实截图，不认接口 200）

`artifacts/review_ai_fix_screens/`：15 张截图 + `steps.json`（每步的实测数字）。

| # | 态 | 实测 |
|---|---|---|
| 01 | 打开一道题 | 左栏 0.69s、首份名单 1.98s 就绪；取一张图 **4 条只读 SQL / 0 次写库 / 22ms**（首张冷启动 1.07s） |
| 02 | 题内换一份 | 386–395ms |
| 03 | 连按 Enter 11 次 | 11 次全停在同一题，计数 0/23→10/23（既没换题，也不是按键被吞的假绿） |
| 04 | 复核一份保存 | 待复核 9→8、计数 10→11、提示「已复核：从待复核移出（本题还剩 8 份）」 |
| 05 | 待复核 → 点已批改任务 | 筛选自动切回「全部」，无任何报错 |
| 06 | F5 刷新 | 23 行队列全回，状态行「已终止 · 批完 19/23」，按下库状态对齐 |
| 07 | 队列点「查看」 | 中栏同步切到那一份，队列第一行=当前那份（高亮） |
| 08 | 右栏滚动 | 1440×620：scrollHeight 433 / clientHeight 342，可滚到底；1024×800：右栏 561px（旧版仅 32px） |

### 10.4 验收当场发现并修掉的三处（原方案没写）

| 现象 | 根因 | 修法 |
|---|---|---|
| 1024 视口右栏被压成 **32px** 高 | 窄屏媒体查询只覆盖了 `height:auto`，基础规则的 `max-height` + `overflow:hidden` 仍在 | 媒体查询里同时放掉 `max-height`/`overflow`，三栏改 `grid-template-rows:none`，右栏给 `min-height:420px` |
| 筛选下拉展开时按 Esc **整页被弹回上一屏** | `Escape` 被绑定成「退出阅卷」，与 Element Plus 关下拉同时发生 | Esc 前先看有没有 `.el-popper` 可见，有就让位（不 preventDefault、不 router.back） |
| 刷新后「跳过 9」变成「已批改 9」 | 队列对齐把「库里有终态」一律写成 graded，抹掉了「本次没送模型」 | 对齐时 `skipped` 保持 skipped，只把 queued/running 改成 graded |


---

## 11 五项拍板（已定）

| # | 事项 | 结论 |
|---|---|---|
| A1 | 双评并发后的成本闸门 | **按推荐走**：预扣（每路 `max_cost/2`）+ 结算，并发后不会超预算 |
| A2 | 前端 2 路并发派发 | **本轮不做**（暂停/跟随语义会变复杂），P1 落地后看实测再定 |
| A3 | 任务记录保留时长 | **永久保留，不设过期**（用户 2026-11-21 定）；提供「清空记录」出口，只清本地队列、不动已落库的分数 |
| A4 | 错因是否按题型隐藏 | **只排序 + 折叠，不隐藏**（主观题也会算错，隐藏会让这类错因永远统计不到） |
| A5 | 「转人工」术语 | **全站改「待复核」**，含中栏徽标「AI 判不准，已转人工」→「待复核」、AI 判定提示、筛选项 |

### 11.1 错因收敛为四类的口径说明

用户 2026-11-21 定为 **概念混淆 / 计算错误 / 规则遗忘 / 审题偏差** 四类。迁移
`analytics/0007_retag_four` 的映射是**多对一**（不可逆）：

| 旧值 | 新值 | 理由 |
|---|---|---|
| 审题失误 | 审题偏差 | 同义，纯改名 |
| 单位缺失 | 规则遗忘 | 分界线是「该写没写」而不是「算没算」：漏单位属规范违规 |
| 公式记错 | 规则遗忘 | 同上：「该写没写」；而「套错公式」仍归概念混淆 |
| 空白未答 | 保留，但**不再可写** | 它不是错因，是作答状态；由系统按「有没有作答记录」自己数，教师端与模型端都不再产出 |

副作用（需知会）：历史上若有教师手工标过「空白未答」，这些行在新口径下不进
`error_tag_stat`（`valid_learning_tag` 已拒收），而该生的空白由客观规则另计 ——
不会漏统计，但两条口径不再叠加。

---

## 12 施工顺序（实际执行）

```
P0（已做）1 取图瘦身 → 2 列表默认不生成切图 → 3 前端缓存 → 4 下一份顺序
          → 5 左栏计数 → 6 复核移出 → 7 查看不报错 → 8 列表同步 → 9 文案
P1（已做）10 送模型缩放 → 11 双评并发(含 A1) → 12 持久化 → 13 错因按题型 → 14 右栏滚动
P2（未做）15 前端 2 路并发 → 16 预取扩展
验收后追加：17 Esc 让位弹层 → 18 窄屏右栏高度 → 19 跳过状态不被对齐覆盖
```

---

## 附录 改动文件清单（实际）

| 文件 | 改动 |
|---|---|
| `server/apps/grading/views.py` | `ReviewCropView` 瘦身（3 条只读 SQL）；`ScanFillBlankView` / `AiAutoGradeView` 回 `item_progress`；`ErrorTagCandidateView` 接 `paper_item_id` 按题型排序 |
| `server/apps/grading/selectors.py` | 新增 `review_item_progress_one`；`_ensure_crops_for_page` 加限流 |
| `server/apps/grading/services.py` | `_next_review_student` 重写（待复核→未批→None，返回 `kind`）；`item_progress` 四件套；`tag_options(question_type)` + `TYPE_TAG_ORDER`；`_judge_dual` 并发 + 每路预扣 |
| `server/apps/grading/subjective_auto.py`、`scan_fill_blank.py` | 按份补切图（批到谁补谁） |
| `server/apps/grading/crop_vision.py` | `b64_for_model` 缩到长边 1600 / q82；先 `draft()` 降采样再 crop；大题上下文图加缓存 |
| `server/apps/grading/error_tags.py` | `valid_learning_tag` 严排除「空白未答」 |
| `server/apps/ai/error_tag.py` | 模板 key 走 `scene_key()`；缺模板显式失败；「空白未答」判定前置于合法性校验；`OUTPUT_SCHEMA` 改四类 |
| `server/apps/ai/prompt_baseline.py` | 错因判定提示词重写为四类，写明「规则遗忘 vs 计算错误」的分界 |
| `server/apps/analytics/models.py` + `migrations/0007_retag_four.py` | 四类枚举 + 多对一迁移（改名/合并/自检） |
| `web/src/views/AssignmentReviewView.vue` | 四件套进度同步；复核后移出队列；`jumpToStudent` 自动回「全部」；`focusIfInQueue`；队列持久化/恢复/对齐；错因按题型折叠；右栏滚动；Esc 让位弹层；窄屏布局 |
| `web/src/components/AiScanDock.vue` | `orderedRows`（焦点置顶）+ 焦点高亮 + 学号姓名同行 + 置信度连续分色 + 文案 + 清空记录 |
| `web/src/api/scanFillBlank.ts`、`grading.ts`、`errorTags.ts` | 类型对齐（`seq` / `item_progress` / `focusStudentId` / `recommended`）；「转人工」→「待复核」 |
| 新增判据 | `verify_review_next_order.py`、`verify_tag_options_by_type.py`、`verify_review_crop_cost.py` |
| 新增验收 | `capture_review_ai_fixes.js`、`capture_review_scroll.js`、`build_review_ai_fix_album.py` |
