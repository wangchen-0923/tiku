# AI 阅卷页整合与主观题自动批改

| 项目 | 内容 |
|---|---|
| 项目 | 知否平台（Django + Vue 重写版） |
| 代码基线 | `D:\tiku`（`server/apps/*`、`web/src/*`） |
| 需求来源 | 2026-11-20～21 四轮评审：批改窗口遮预览 / 预览不同步 / 待复核无入口 / AI 看卷面是否该留 / 主观题也要自动批改 |
| 实施范围 | 阅卷页布局重构（AI 区停靠）、预览跟随、待复核入口、砍「AI 看卷面」、主观题「自动落分 + 异常转人工」 |
| 文档状态 | **已实施**（2026-11-21，T0–T9 全部落地，见 8.4 实测数字） |
| 编制日期 | 2026-11-21 |

## 0 一句话结论

把「AI 批改」从**一个 780px 弹窗 + 散落在评分栏的按钮**，改造成**预览下方一个常驻 AI 区**；把批改对象从**填空题专属**扩到**主观题**；两类题统一成一种形态 —— **AI 批量自动落分 + 异常转人工复核**。同一批改动里删掉「AI 看卷面」：**AI 只做「判」，不做「看」**。

## 1 决策台账（四轮评审结论）

| # | 议题 | 结论 | 依据 |
|---|---|---|---|
| D1 | 批改窗口遮住预览 | **停靠**到预览下方，可拖高、可收起；删除右下角浮条 | 弹窗 `780px` 覆盖中栏（`AiScanFillPanel.vue:124`），老师看不到图只能盲信分数 |
| D2 | 预览不随批改切换 | **跟随**：批到谁，预览与该生分数框一起切过去 | 实测批 18 份时中栏一直停在老师手选的那一份，看不出 AI 在判谁 |
| D3 | 待复核没入口、题目上也没显示 | **四入口** + 后端按题计 `needs_review` | `NEEDS_REVIEW` 不在 `SCORE_FINAL_STATES`（`constants.py:280`），被算进「未批」，左栏 `7/23` 看不出有 2 份是「批过不敢定稿」 |
| D4 | 「AI 看卷面」有无意义 | **删除前端入口**，后端端点保留为内部/P2 基座 | 见 2.2 证据链：产出零下游消费，人眼 1–3 秒胜过它 8–15 秒 |
| D5 | 「AI 批改这一份」有无意义 | **保留但降级**：只作队列内「重批」，不做主入口 | 主流程必须是批量；单份的正当用途是补救遗留、试批校准、怀疑认错字 |
| D6 | 主观题只给建议、永不落分 | **改为自动落分 + 异常转人工** | 用户口径：AI 批改的意义是解放老师；只建议等于把 45 次判断原样还给老师 |
| D7 | 自动落分的前提 | **强制双评一致**才算过闸；`ESSAY`/`DRAWING` 不自动落分 | 见 3.2：置信度是模型自评且未校准（P2 才做），双评是唯一能自证的质量闸门 |

> 图 1｜四轮结论的落点：三个界面问题 + 两个能力问题，收敛为「停靠 + 跟随 + 四入口 + 一条统一批改链」（插图位）

## 2 判断依据（为什么这么改）

### 2.1 现状的三个硬事实

| 事实 | 位置 | 后果 |
|---|---|---|
| 批改窗口是 `el-dialog width=780px top=6vh` | `web/src/components/AiScanFillPanel.vue:122` | 中栏是 `minmax(0,1fr)`（`AssignmentReviewView.vue:2272`），弹窗直接压掉一半答题图 |
| 队列只驱动窗口，不驱动页面导航 | `runAiScanLoop()`（`:839`） | 批改是黑箱：图不动、分不回填，老师只能盯清单里的字 |
| 题目进度只算「终态 / 总数」 | `review_item_progress()`（`selectors.py:628`） | `NEEDS_REVIEW` 混进 `pending`，左栏无法表达「待复核」 |

### 2.2 「AI 看卷面」该砍的证据链

| # | 事实 | 位置 |
|---|---|---|
| 1 | 转录全库只有两个调用点：一个按钮、一个批改流水线内部步骤 | `views.py:900`、`scan_fill_blank.py:330` |
| 2 | 判分链路**自己直接送图**，不经过转录：主观题建议走 `score_crop_images()` | `services.py:2904` |
| 3 | 答案聚类的文字来自 `Response.answer_json`（线上作答），扫描件没有文字 → **转录产出零下游消费** | `answer_cluster.py:283` |

时间账（同一张图）：

| 做法 | 45 份填空耗时 |
|---|---|
| 全手动 | 45 × 约 20s ≈ 15 分钟 |
| AI 批量 + 复核 3 份 | 45 × 8–15s ≈ 7 分钟**无人值守** + 复核 1 分钟 ≈ 净省 13 分钟 |
| AI 看卷面（逐个点） | 45 × 10s ≈ 7.5 分钟**必须盯着点** + 还得自己判 15 分钟 = **比手动更慢** |

而且它不只是无用：实测学生写 `70~80`、切图只框到 `70` 时，AI 认作「70」。老师**先**看到这行字，很容易顺着"机器读出来的"判 —— 恰恰在切图不全、最需要人眼补位时出错。结论：转录只作为**判决书的证据**随结果呈现（"AI 认作 70~80，判 2 分"），不单独成为一个功能。

> 图 2｜AI 能力的边界：判（建议/批改/判等）留，看（转录）只作为判的前置且不单独呈现（插图位）

## 3 目标形态

### 3.1 布局

```
┌─────────┬───────────────────────┬──────────┐
│ 题目清单 │  预览（答题图，跟随）  │ 人工评分  │
│ + 待复核 │  ↑ 顶部徽标：AI 识别中 │ 纯录入    │
│   徽标   ├───────────────────────┤          │
│         │  AI 区（停靠 · 可拖高）│          │
└─────────┴───────────────────────┴──────────┘
```

- `.review__body` 保持三栏 `264px / 1fr / 360px`（宽屏 `280/1fr/420`），中栏内部改 `flex` 纵排。
- AI 区默认 **300px**，可拖 **180–560px**，收起后是一条 **36px 窄条**（保留进度与暂停/终止）；高度记 `localStorage`。
- 预览 `flex:1; min-height:260px`，任何窗口高度下都优先保证「有图可看」。

### 3.2 AI 区结构（两个页签）

| 页签 | 显示条件 | 内容 |
|---|---|---|
| **批改队列** | 一切题型 | 开始批改本题（全班）/ 暂停 / 继续 / 终止 / 重批已批过 / 跟随预览；进度条与统计；逐份清单（AI 给了多少 · 为什么信 · 状态 · 耗时 · 查看 · 重批）；结束态「直接落分 N 份 · 转人工 M 份 → 只看这 M 份」 |
| **评分建议** | 主观题 | AI 评分建议 / 双评仲裁 / 建议理由与逐点建议 / 采纳建议 |

题目级工具（与页签并列）：**答案聚类**（只读，不套分）。线上填空题的「AI 判等」作为队列页签顶部工具按钮，仅在「无切图 + 规则拿不准」时出现。

### 3.3 一条队列，两种链路

| | 填空题（已上线） | 主观题（本方案） |
|---|---|---|
| 输入 | 精确题块图 | 题干 + 评分点 + 作答文本 + 精确题块图 |
| 中间步骤 | 视觉转录 → 逐空判等 | 逐评分点推理（含双评） |
| 落分条件 | 认得出 + 空数对得上 + 非漏读 + 非已定稿 | **双评一致** + 逐点判得出 + 置信度过线 + 非已定稿 |
| 落分方式 | `method=AI_TRANSCRIBE`、`AUTO_GRADED` | `method=AI_SUBJECTIVE`、`AUTO_GRADED`、`graded_by=NULL` |
| 异常 | 认不清 / 空数不符 / 漏读 / 无切图 | 见第 4 章判据 |
| 异常处置 | `NEEDS_REVIEW` + 暂记分 | `NEEDS_REVIEW` + 暂记分与 `subs` |

前端只认一个结果结构 `AiGradeResult`（把现有 `ScanFillResult` 泛化），两个后端端点保证键名一致。这样「一个队列两种链路」落在契约层，而不是在模板里分叉。

> 图 3｜统一批改模型：两条输入链路，一个落分闸门，一个异常出口（插图位）

### 3.4 显示口径（沿用 P1 的教训，别混用）

- `graded`（∈`SCORE_FINAL_STATES`）只用于**计数**；
- `has_verdict`（∉`{PENDING, VOID}`）用于**显示**——`NEEDS_REVIEW` 必须看得见分数与状态；
- `needs_review` 是本方案新增的独立计数，**不进 `pending` 的语义**，只在界面上并列展示。

## 4 异常判据（唯一口径）

| # | 异常 | 判据 | 处置 |
|---|---|---|---|
| 1 | 模型说判不了 | `status ∈ {UNSURE, FAILED, UNKNOWN}` | 转人工 |
| 2 | 输出不干净 | `status = PARTIAL`（有点越界/编号不存在/被剔除） | 转人工 |
| 3 | 有点判不出 | 任一评分点 `suggest == null` | 转人工（**绝不按 0 补**） |
| 4 | 模型没把握 | `confidence < threshold_confidence`（默认 **0.8**） | 转人工 |
| 5 | 两模型打架 | `spread > max_score × threshold_ratio` 且仲裁后仍超 → `disagreement` | 转人工 |
| 6 | 证据不全 | `ai_suggest` 缺失，或无 `call_log_id` | 转人工（不可追溯的分不许落） |

判定器写成**纯函数**，零 IO、零成本可单测：`classify_auto(out, rules) -> Verdict(ok: bool, code: str, reason: str, detail: dict)`。

### 4.1 自动落分的前置条件（硬闸门）

1. **机构开关** `org.ai_config.grading_auto.enabled`，默认 `false`；
2. **双评必须可用**：`grading_dual.models` 少于 2 个 → 自动落分整体不可用，界面写明原因（不退化单评硬上）；
3. **题型白名单**：`SHORT_ANSWER / ANALYSIS / CALCULATION` 可自动；`ESSAY / DRAWING` 只给建议；
4. **已定稿不覆盖**：`TEACHER_CONFIRMED / TEACHER_MODIFIED / MANUAL_ENTERED` 一律跳过。

> 图 4｜判定流程：六类异常任一命中即转人工，全通过才落 `AUTO_GRADED`（插图位）

## 5 后端设计

### 5.1 枚举与迁移

| 项 | 内容 |
|---|---|
| `GradingMethod.AI_SUBJECTIVE` | `"AI 主观题批改"`。与 `AI_EQUIV`/`AI_TRANSCRIBE` 分开，**可按 method 一键筛出全部 AI 落分**给教研抽查 |
| 迁移 | 仅 choices 变更，无新列（`0007_add_ai_subjective_method.py`） |
| `ScoreResultQuerySet.auto_graded()` | 补新 method（漏了会被统计成"非自动"，与 `AI_TRANSCRIBE` 同一个坑） |

### 5.2 服务层

新增 `apps/grading/subjective_auto.py`：

```
ensure_score_row() → SubjectiveScoreService.suggest_one(dual=True)
  → classify_auto()  ── 通过 ──→ enter_manual_score(source="ai", sub_scores=…)
                     └─ 不通过 ─→ _write_review(暂记分 + subs + NEEDS_REVIEW)
  → after_score_change(trigger="AI_AUTO_SUBJECTIVE")
```

关键点：

- **复用 `enter_manual_score`**（`services.py:531`）加 `source: "manual" | "ai"`：校验、幂等、审计只有一套；`source="ai"` 时 `state=AUTO_GRADED`、`method=AI_SUBJECTIVE`、`graded_by=NULL`（模型字段本已注明"自动评分时为空"，`models.py:125`）。
- **异常份也写分**：`score` 与 `subs` 照写（界面要显示"AI 判 8 分，待复核"），状态 `NEEDS_REVIEW`，统计不计入（见 5.6 的前提修复）。
- **`subs` 必须写**：学情按小问聚合只认 `score_points.subs`（`item_analysis.py:204`）；不写就等于放弃小问诊断。

### 5.3 状态机补边

`NEEDS_REVIEW → AUTO_GRADED`（`common/state.py:110` 矩阵）。理由：重批后置信度够了，这一份应从"待复核"变成"已自动批"。不补会直接 409。审计理由写清"AI 重批通过"。

### 5.4 证据与审计

`score_points.ai_auto = {at, provider, models[], prompt_version, confidence, spread, threshold, call_log_id, initiator_id, rule, subs:[{no, suggest, reason}]}`

| 审计动作 | 时机 |
|---|---|
| `A_SCORE_AI_SUGGEST`（已有） | 每次取建议 |
| `A_SCORE_AI_AUTO`（新增） | AI 落分成功 |
| `A_SCORE_AI_ADOPT`（已有） | 教师采纳/改判后确认 |

三者分开记：P2 的校准需要「建议值 vs AI 落分值 vs 教师最终值」三列，合并就再也拆不开。

### 5.5 接口清单

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `assignments/{id}/ai-auto-grade/` | 新增。主观题单份：`{student_id, paper_item_id}` → `AiGradeResult` |
| POST | `assignments/{id}/ai-scan-fill-blank/` | 已有，填空单份 |
| GET | `assignments/{id}/review/items/` | **变更**：每项加 `needs_review` |
| — | `scores/{id}/ai-transcribe/` | **保留但不对教师开放**（内部/P2 聚类基座），文档标注现状 |

`AiGradeResult` 统一键：`status / state / score / max_score / subs / transcription / confidence / note / error / cost_yuan / method`。

### 5.6 前置修复 T0：统计口径把「未批」当「有分」

`compute_item_stats()` 与总分兜底都只 `exclude(state="VOID")`（`item_analysis.py:192`、`:135`），于是：

- `PENDING` 空行（`score=0`）被当成 0 分样本 → **拉低均值、虚增样本量**；
- `NEEDS_REVIEW` 的暂记分被当成真实分 → 进均值、进区分度。

本功能会大量造出这两类行（每题每份都有行），**不先修就会把学情算错**。修法：三处取数改为 `state__in=list(SCORE_FINAL_STATES)`，并核对 `ResponseService.recalc_total()`（`response/services.py:821`）同口径。属**修复**，会让历史报表数字变化（均值上升、样本量下降），需在验收报告里注明。

> 图 5｜留痕四面：ai_suggest（建议）→ ai_auto（自动落分证据）→ subs（逐点明细）→ ai_adopted（教师采纳/改判）（插图位）

## 6 前端设计

### 6.1 组件划分

| 文件 | 动作 |
|---|---|
| `components/AiScanDock.vue` | **新建**：停靠壳（头部/页签/收起/拖高）+ 队列页签，队列 UI 从旧弹窗平移 |
| `components/AiScanFillPanel.vue` | **删除**（内容并入 Dock） |
| `views/AssignmentReviewView.vue` | 中栏包 `midcol`；`rowFilter` 三态；`followStudent()`；左栏徽标；右栏 AI 按钮迁出；删除 `aifloat` 与转录弹层 |
| `api/scanFillBlank.ts` | `ScanFillResult` → `AiGradeResult` 泛化；队列类型改名 |
| `api/grading.ts` | `ReviewItemProgress` 加 `needs_review` |

### 6.2 跟随规则（最易出事的一处）

```
派发某一份前 → followStudent()：index 跳到该生 + syncInputs()，记基线值
这一份批完   → 更新该行 → 若输入框仍等于基线，把 AI 分数写进输入框
             → 中栏顶部徽标：AI 识别中… / AI 给 2.00 分 / 转人工
老师改过     → 不覆盖，AI 区提示「你手动改过，AI 结果未写入（库里已存）」
```

跟随默认开，队列里可关。暂停/终止语义不变（等手上这份批完，文案照旧写明）。

### 6.3 待复核四入口

| 入口 | 行为 |
|---|---|
| 左栏题目徽标 `待复核 2` | 点击 = 切题 + 自动筛「只看待复核」 |
| 中栏筛选「只看未批 / 只看待复核 / 全部」 | 前端按 `score_state === 'NEEDS_REVIEW'` 筛（列表 ≤200 条） |
| 结束态「转人工 M 份 → 只看这 M 份」 | 一键筛出逐份核 |
| 逐份清单「查看」 | 跳该生（已有） |

左栏同时把两类分开显示：`7 已批 · 2 待复核 / 23`。

### 6.4 右栏清洗

保留 4 个「判」类动作：AI 评分建议、双评仲裁、用建议、采纳建议（后两者是同一函数 `adoptSuggest()` 的两处入口）。迁出：AI 看卷面（删除）、AI 批改这一份（→ 队列行内「重批」）、AI 判等（→ 队列页签工具）。

并修一处既有缺陷：`sugbar` 无题型条件（`AssignmentReviewView.vue:1701`），填空题上也会显示这两个按钮，点下去返回 `SKIPPED_NOT_SUBJECTIVE` —— 对班里最多的题型就是一次白点击。补 `v-if` 只对主观题显示。

## 7 任务清单与出口判据

| # | 任务 | 出口判据 |
|---|---|---|
| T0 | 统计口径修复（5.6） | `verify_item_stats_states.py`：造 PENDING/NEEDS_REVIEW 行，断言不进 `n`/`mean` |
| T1 | 枚举 + 迁移 + `auto_graded()` | `django check` 0 issue；`auto_graded()` 能捞出 `AI_SUBJECTIVE` |
| T2 | `classify_auto()` 纯函数 | 六类异常各一例 + 全通过一例，断言 code 与 reason |
| T3 | `source="ai"` 落分 + 状态机补边 | 落分后 `state=AUTO_GRADED`、`method=AI_SUBJECTIVE`、`graded_by IS NULL`；`NEEDS_REVIEW→AUTO_GRADED` 不 409 |
| T4 | 主观题单份端点 | 真实 1 份：通过→落分；构造低置信→`NEEDS_REVIEW` 且 `needs_review` 计数 +1 |
| T5 | 「一个队列两种链路」 | 同一前端队列跑填空题与主观题各 1 份，结构一致 |
| T6 | 停靠 AI 区 + 收起 + 拖高 | 预览不再被遮挡；收起后进度与暂停/终止仍可点 |
| T7 | 跟随预览 + 防覆盖 | 批 3 份，中栏依次切到 3 人；手动改过的那份不被覆盖并有提示 |
| T8 | 待复核四入口 | 四入口分别能筛出同一批 `NEEDS_REVIEW` |
| T9 | 删「AI 看卷面」+ `sugbar` 题型条件 | 主观题/填空题屏上按钮集合符合 6.4 |

## 8 验收

### 8.1 脚本

| 脚本 | 要求 |
|---|---|
| `verify_ai_auto_grade.py`（新） | 判定器全分支 + 落分字段 + 状态机边 + 已定稿不覆盖；落库项一律在 `transaction.atomic()+set_rollback(True)` 内自建 |
| `verify_item_stats_states.py`（新） | T0 口径 |
| `verify_scan_fill_blank.py` | 保持 20 通过 / 0 失败 |
| `verify_review_fixes.py` | 20 通过 / 0 失败，补 `needs_review` 与库内行数一致 |
| `verify_grading_services.py` | 145 通过 / 0 失败 |
| `verify_p1_regression.py` | 7/7 |

### 8.2 界面（真实截图 8 态，已执行）

停靠入口 → 跟随预览 + 实时结果 → 暂停（手上这份会批完）→ 收起态 →
批完自动切下一题 → 结束态待复核入口 → 主观题同一队列 → 双评后落分/转人工。
逐张目视质检，空白/遮挡/错行一律重拍；产物 `artifacts/ai_dock_screens/`
（8 张 PNG + `index.html` 相册 + `AI批改区停靠版-截图长图.png`）。

### 8.3 数据判据

跑完一个班后必须能回答：直接落分 N 份 / 转人工 M 份 / 跳过 K 份，且 N+M+K = 应交份数；每份落分都能追到 `call_log_id`。

### 8.4 实测数字（2026-11-21）

| 项 | 要求 | 实测 |
|---|---|---|
| `verify_item_stats_states.py` | T0 口径 | **15 通过 / 0 失败** |
| `verify_ai_auto_grade.py` | 判定器全分支 + 落分 + 状态机边 + 四闸门 | **36 通过 / 0 失败** |
| `verify_review_fixes.py` | 含 `needs_review` 与库内行数一致 | **24 通过 / 0 失败** |
| `verify_grading_services.py` | 145/0 | **145 通过 / 0 失败** |
| `verify_scan_fill_blank.py` | 20/0 | **20 通过 / 0 失败** |
| `verify_grading_quality_loop.py` | 103/103 | **103 通过 / 0 失败** |
| `verify_p1_regression.py` | 7/7 | **7 通过 / 0 失败** |
| `vue-tsc --noEmit` / `django check` | 0 错误 / 0 issue | **0 / 0** |
| 填空题一个班（第 31 题 18 份） | N+M+K = 应交 | 7 给分 + 11 转人工 + 5 跳过 = **23**（= 该题应交 23 份） |
| 主观题一个班（第 1 题 4 份） | 同上 | 3 给分 + 1 转人工，另 4 份已定稿跳过，实付 **¥0.04** |

截图实拍又抓出 6 个接口测不出的缺陷并当场修完（详见验收报告 10i.5）：满分显示 0、
空状态自相矛盾、收起态被裁、顶栏被长徽标挤成竖排、切题后徽标残留、
「只看转人工」筛错题目、主观题行误显示「没认出内容」。

## 9 风险与边界

| 风险 | 说明 | 处置 |
|---|---|---|
| 判宽了、学生已看到分 | 系统没有"成绩发布"闸门（`published_at` 是作业发布时间） | 本轮不加闸门；复核前在教师端显眼标「AI 判 · 未复核」；是否加闸门列为待定 |
| 阈值缺依据 | 0.8 是拍的，置信度未校准 | 首周单班试跑，攒 100 条「AI 分 vs 教师最终分」再定；P2 做校准 |
| 统计口径变化 | 自动落分↑、人工录入↓ | 报表加脚注说明口径；按 method 可分离 |
| 复核成本转移 | 转人工的那几份仍需人看 | 目标是把 45 压到 3–5，不是 0 |

**不做**：后端任务队列（关浏览器继续跑，属 P2）；按簇批量确认复核（复核本质是逐份核图）；`ESSAY/DRAWING` 自动落分。

## 10 参数与默认值

| 参数 | 默认 | 位置 |
|---|---|---|
| `grading_auto.enabled` | `false` | `org.ai_config` |
| `grading_auto.threshold_confidence` | `0.8` | 同上 |
| `grading_auto.types` | `[SHORT_ANSWER, ANALYSIS, CALCULATION]` | 同上 |
| `grading_dual.threshold_ratio` | `0.2` | 已有（`services.py:2639`） |
| `grading_dual.merge` | `lower` | 已有 |
| AI 区高度 | 300px（180–560） | `localStorage` |
| 单份成本上限 | 0.03 元（双评 ×2、仲裁 ×3） | `services.py:2439` |

## 附录 A 关键代码位置索引

| 主题 | 位置 |
|---|---|
| ~~批改弹窗~~（已删） | 原 `web/src/components/AiScanFillPanel.vue`，现由停靠区替代 |
| 停靠 AI 区 | `web/src/components/AiScanDock.vue` |
| 停靠区与题目对齐 | `AssignmentReviewView.vue` 的 `ensureDockItem()` / `pickItemByUser()` |
| 结束态待复核入口 | `AssignmentReviewView.vue` 的 `reviewRunItem()` / `onlyReview()` |
| 判定器（纯函数） | `server/apps/grading/subjective_auto.py` |
| 自动批改编排 | `server/apps/grading/services.py` 的 `SubjectiveAutoGradeService.grade_one()` |
| 三栏布局 | `web/src/views/AssignmentReviewView.vue:2266` |
| 队列控制器 | `AssignmentReviewView.vue:718`（`aiRun`）、`:839`（`runAiScanLoop`） |
| 题进度聚合 | `server/apps/grading/selectors.py:628` |
| 主观题建议 | `services.py:2859`（`suggest_one`）、`:2617`（`_dual_config`） |
| 人工录分 | `services.py:531`（`enter_manual_score`） |
| 建空行 | `services.py:2558`（`ensure_score_row`） |
| 状态机矩阵 | `server/apps/common/state.py:101` |
| 转录服务 | `server/apps/grading/crop_vision.py:33` |
| 学情取分 | `server/apps/analytics/item_analysis.py:192`、`response/services.py:821` |

## 附录 B 待拍板（三件事）

| # | 事项 | 推荐值 | 状态 |
|---|---|---|---|
| B1 | 自动落分是否强制双评 | 强制；没配够双模型 = 该机构自动落分不可用 | **已按推荐值实施**（`dual_ready()` + `SKIPPED_DUAL_UNAVAILABLE`，不退化单评） |
| B2 | 作文/作图是否自动落分 | 不；只给建议 | **已按推荐值实施**（`AUTO_TYPES` 不含 `ESSAY/DRAWING`） |
| B3 | 是否加"复核前学生不可见" | 本轮不加，先攒偏差数据 | **本轮未加**（记入验收报告 10i.6 边界 ②） |
