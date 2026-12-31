# 知否（zhifou）· 开发交接总结

> **给接手者（DeepSeek harness）**：本文自包含。接手后先读本文 + `AGENTS.md`，再按第 7 节直到当前断点。
> 项目根目录 `D:/tiku`，后端 Django、前端 Vue3。注意：这是 **Django 版（后端 8001 / 前端 5173）**，
> 不要与公司内部另一套 NestJS/TypeORM 版 `zhifou-backend`（3000/8080）混淆。
> 最后一次整理提交：`e5475df`（2026-12-10），分支 `main`，工作区干净，累计 105 次提交。

---

## 1. 项目一句话

面向中职专业课教师/学生的「命题 → 组卷 → 发布 → 答题 → 批改 → 学情 → 个性化练习回流」闭环平台，
含两条教材知识库（机械基础 JXJC / 零件测量 LJCL）、AI 全链路（出题/组卷/批改/排版/知识库）、
多租户机构与资产权限体系。Monorepo：`server/`（Django/DRF）、`web/`（Vue3+Vite+Element Plus）、
`scripts/`（验证与运维）、`docs/tech/`（55 份技术文档）。

---

## 2. 环境（只有这一套对，排障细节见 `.workbuddy/memory/ENV.md`）

```
python: C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe  # 3.12
PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server"      # .devdeps 全 cp312，换 3.13/3.14 会「all 缺」
DJANGO_SETTINGS_MODULE=zhifou.settings.local       # 脚本另需 sys.path.insert 两个目录
PG 127.0.0.1:15433/zhifou/zhifou，Redis 16380，ZF_CACHE=locmem
后端 runserver 127.0.0.1:8001 --noreload；前端 pnpm dev → 5173
账号：sysadmin/zf@sysadmin2026（平台管理员，org 空，带 _org_id 的接口全 403）
      admin/zhifou@2026（机构管理员，org=1）
```

**五条记死**：
1. `start.py` 活着时**别自己起 runserver**（抢 8001 会挤出「health 有人答、配置却是默认 6379」）。
   我后台起的 runserver/vite **活不过一轮对话**，要长期挂只能让用户在终端跑 `python start.py --restart`。
2. 漏 `ZF_DB_PORT` 会连到 **5432**（另一项目同名库同密码）**能查能写、一字不报** → 连库先打印 `host:port/name`。
3. 「重启没生效」比 bug 更常见：判据是 `/health/` 的 `code_stamp`；traceback 行号与磁盘源码对不上＝旧字节码。
4. 端口是否空闲只有 `netsh int ipv4 show excludedportrange` 算数（5173 曾落进 winnat 预留段）。
5. 跑迁移没重启＝老接口整片 500；新列一律带 `db_default`。

---

## 3. 开发内容总览（按主线，时间跨度 2026-10-19 → 12-10）

### A. 部署与工程基建
- 云托管方案评审后转**自有服务器部署**：`deploy/server/` 15 文件；备案未下时改用公网 IP + 8001 + 系统 Nginx。
- 一键启动脚本 `start.py` / `start.bat` / `start.sh`（自设 16380、跑迁移、等 `/health/`、Ctrl+C 双停）。
  后续补丁：前端早期退出重试、端口释放等待；服务边界见 `ENV.md`。
- **腾讯云轻量 124.220.77.198** 上线（11-22 首次，12-04 多次更新）；代码 `COPY ./server/ /app/`，
  改 `.py` 必须 `docker compose build web` + `up -d web worker_calc worker_io beat`。
- 因 GitHub 代理 443 被拒，仓库迁 **Gitee**（origin）；Gitee/GitHub 双推。
- 手机真机 https 隧道 `scripts/start_tunnel.py`（cloudflared，需 `VITE_ALLOWED_HOSTS=.trycloudflare.com`）。
- 打包脚本曾因通配排除 `media` 误删业务应用 `server/apps/media`，已修（打部署包先确认 `apps/media/apps.py` 在）。

### B. 题库 / 导入 / 配图（ingest · questionbank · media）
- **导入题目全链路**：多轮修复（2.1–2.7、G1–G5、六组 A–F、17 项收尾、第三轮 A/B/C/D、第六–八轮），
  AI 后台化（ThreadPoolExecutor + TaskRun）、自定义 API Key「先测后存」、科目多选 `course_ids`。
- **手动框选切题**：`SelectionCanvas` 坐标只换算一次；批次 `purpose` 分 BANK/MANUAL。
- **AI 校对** `proofread_ocr`（字符级，偏移只对脱敏文本有效）+ **整卷批量校对**（异步、逐字段扣积分、预检余额、不足即中止）。
- **配图链路**：图库、挂图/换图/批量确认、一键分割（先挂新再删原图）、选项图 F3 只落 `QuestionImage(OPTION_A~D)`、
  跨机构读图只走 `/media/public-figures/{id}/content/`（五道闸门，不满足 404 不 403）。
- **答案册**三段不可合并：`read_lines() → parse_entries() → match_items()`；冲突不动卷面 `answer`。
- **卷面预览**列表⇄卷面+放大窗；配图位置只抄 `layout.py:1309` 一条判据；纯图片选项题 `options` 为空，判有无选项用 `optionLabels()`。
- **整题化（一题多问）**：1 条 `PaperItem` + N 个小问存 `Question.sub_questions`；小问口径只三处（
  `_item_subs()` / `answer_text_of()` / `normalize_sub_answers()`）；作答落 `answer_json["subs"]`，键名对不上直接 400。
- **公式精确识别 L0 矢量层**、Word 先转 PDF 再抽取（三档后端，全不可用抛 `DOCX_CONVERT_UNAVAILABLE`）。
- 题目卡（使用记录/缺图标记/难度柱/折叠答案）、「没组过卷」筛选、**一题多知识点（主 1 + 相关 N）**。
- 练习册入库：从扫描 PDF OCR → 可编辑 docx → **视觉重识别**，最终 **735 题**（填空228/判断225/单选202/简答80）；
  全库 2315 题润色（格式+答案校准+模板解析，不重算 `stem_hash`）。

### C. 答题卡 / OMR / 阅卷（sheet · omr · response · grading）
- 阅卷与质量闭环六项任务；答题卡识别+批改展示；OMR 阈值离线回放、置信度语义梳理、填空设置/行距。
- **AI 阅卷升级**：P0 填空等价判定 → P0.5 题块精确裁切 → P1 逐评分点建议分 + 双评仲裁 + 答案聚类；
  扫描填空 AI 自动批改 + 可见可控的批改窗口；手机扫码采集 H5 页。
- 阅卷页 17 条实测问题、填空多答案 + 阅卷时更正标准答案、主观题阅卷四项修复。
- **批改术语两维度分开**：学生维度（人）=待批改；题目维度（题）=待录分（`verify_grading_terms.py` 10/10 守两张表逐字一致）。

### D. 作业 / 班级 / 学情（assignment · org · analytics · practice）
- **精准作业五步闭环**：方案 v1→v4 定稿 + 实施（用户「案例数据只是观察，不必复刻」）。
- **班级工作台 + 座位表/排座/导出**：三维排布（排×桌列×每桌人数）、座位四态、草稿与已保存分离、乐观锁同座 409。
- **班级学情画布 P0**：掌握度按「任务」聚合，不按知识点；`mastery_task=Σ(den·mastery)/Σden` 精确；
  `den` 落 `KnowledgeMastery.evidence_weight`；首屏只调 `classrooms/{pk}/overview/`。
- **实物收交 P1**：`hand_in` 教师写、`status` 系统写，唯一读法 `effective_hand_in()`，默认 UNKNOWN≠未交。
- **卷子进度时间线 P2** 七段：草稿→发布→收卷→批改(按人)→分析→讲评(只能手工)→回流。
- 班级/跨班看板、任务中心（导航第 12 项）、作业发布向导、搜索/关闭/归档/草稿删除、座位图框选批量收交。
- 班级板块定位拍板：重心＝任课教师的教学工具，班级管理只做顺手小工具；准入两条（复用已有数据 / 输出反哺教学链路）。

### E. 知识库 / 知识体系（knowledge）—— 最近的主战场
- 知识体系升级（考纲标签 + 六段条目 + 版本快照）；**独立知识库板块** P1→P4.6 HTTP 闭环（四库制）。
- 两门教材重建：JXJC **5项目/22任务/262点**；LJCL **6章/22任务/203点**，国标校核 681→684 条。
- 资料→知识卡闭环 P4/P4.5（异步拆解）；知识卡收口为单段正文（六段 structure 物理删除）；待匹配入库+自动/手动匹配。
- **两阶段重建**（12-06）：阶段一改教材数据、阶段二改机器；活块 JXJC 149→625、LJCL 266→527，
  覆盖率 86.1%→95.6% / 84.1%→91.3%，页眉页码残留 0，跨任务错绑 0。
- 块质量体检（A/B/C 分级 + 缺陷带 + 锚点清单，下沉到 `apps/knowledge/block_scan.py`）、语义回挂、逐条修订。
- 知识卡标题治理：3060 张 v2（0 跳过 0 失败），仅剩 3 张孤儿卡待人工定归属。
- **段体系落地**（12-06）：`KnowledgeDocumentSegment` 替代原文块，`extract_and_chunk` 停写块改落段；
  段动作 `section_action`(NEW/UPDATE/SKIP) + `apply/` 执行器 + `match_kb_entry` 复核；删除旧 `KnowledgeBaseView.vue`。
- 12-10 将知识体系与知识库合并为**单板块**（中枢/资料/复核三视图）。

### F. 权限 / 多租户 / 积分（common · accounts · org · billing）
- 导航收敛（11→8 项）；个人中心、积分账本、自定义 Key、提示词模板中心；知识库条目归属教师个人。
- **资产权限与共享体系改造**：列表一律 `scope_assets()`；读写判据拆两份 `can_read_content()` / `can_write_content()`；
  公共题库上传→审核→全校可见；教师积分月配额三态列（`null`=跟随角色 / `0`=不发 / 正数=固定）。
- 修教师越权改删同校资产（V-166）、管理员「看全校但不混合」（独立资产管理页，他人资产只读）。

### G. AI 编排（ai）
- Celery 接线、异步任务中心、AI 生题落地 + 前端、错因分析（AI 先判 + 老师一键审）。
- 提示词体系重编：parse v4 增 `source_entries`/`sibling_titles`，多场景升版，`seed_prompt_templates --bump`。
- **真实链路已跑通**：凭据在 `billing.ApiCredential` 表（不在 .env），15/0；生题型用 `SINGLE_CHOICE`。
- 引文三档归因（EXACT/NEAR_MISS/PARAPHRASE/FABRICATED）+ 四因子置信度
  `0.40×引文 + 0.25×块质量 + 0.20×锚点 + 0.15×自洽`；去重三闸（限同知识点，别按 org 全局）。

### H. 验证体系 / 质量基建
- pytest 26→156 条；`scripts/run_verify_all.py` 200+ 脚本；**数据水位线**（行数掉了就红）。
- 全量从 92/97 → **216/217**；调度器用 `capture_output` 曾卡死 40 分钟，续跑用文件重定向。
- 界面健康检查（12 页面扫可见文本）；**用户明令：开发完成必须真实界面截图验业务**（见第 8 节）。

### I. 前端体验 / 组件收敛
- 55 个 vue-tsc 类型错误清零；前端元素普查（86 个 .vue）；空状态/页头/抽屉/表格 RowActions 收敛。
- 全站业务与教师体验审查四批 + 视觉精修；用户截图反馈五处界面问题；`--zf-primary` 变量不存在（靠 fallback 硬编码蓝）已统一为 `--zf-brand`。

---

## 4. 业务口径定稿（不可改回去，全文见 `.workbuddy/memory/RULES.md`）

- **所有权**：班级归教师个人；试卷/题库/作业列表一律 `scope_assets()`（默认只看自己，管理员显式 `?owner_id=` 才看他人）；
  读 `can_read_content()`、写 `can_write_content()`（管理员写也只认创建者）；知识库读共享写归个人；
  无主资产（`created_by IS NULL`）ORG_ALL 可写、教师不可写。
- **跨机构读图**只走 `/media/public-figures/{id}/content/`，老端点 `assets/{id}/content/` 永不放开；
  出图路径只由后端 `content_url` 给，前端不许拼。
- **组卷池**只一处 `QuestionQuerySet.usable_for_paper()`（状态+配图确认态+「提到图但无图」）。
- **掌握度按任务聚合**；不可用 `effective_samples` 代替 `den` 加权（偏差 0.0403 vs 0.0017）。
  `run_verify_all.py --only analytics` 曾清空掌握度，已修为只删自建学生。
- **积分月配额**用 `is None` 区分三态；`Decimal("0")` 是 falsy，别写 `monthly_quota or ...`。
- **真题库**不进 `question` 表；画像只算 `verified=True`；「近 3 年」锚点＝库里最新一年。
- **一题多问**小问不拆掌握度（拆了会让 8 分大题占 3 倍权重）；任一主观小问→整题交人工。

---

## 5. 高频坑（完整判据见 `.workbuddy/memory/PITFALLS.md`）

- **静默降级最高频**：`setdefault`、`?? 默认值`、`dict.get()` 判真假、参数名不匹配、`CharField(choices=)` 零约束都不抛错。
  ★ ORM 上最毒的是 `getattr(obj,"字段","")`：`Question` 只有 `stem_text`，写 `stem` 就恒空串、整列「（无题干）」而接口 200 → 一律直接属性访问。
- **字段双写**：`Question` 有 `stem_text` 与 `stem_html`（界面渲染 `stem_html`），解析同理 `explanation_text/html` — 改题干/解析必须双字段同写，截图才不会「一字未变」。
- **字段名别凭记忆**：`KnowledgeNode` 挂 `task`（无 chapter），`KnowledgeEntry` 有 `chapter`；`User` 显示名是 `real_name` 不是 `name`。
- **活库数据不能进断言**：要么结构性对账，要么在必定回滚的事务里自建；否则显式 skip 写原因，不许 `check(True)` 顶替。
- **幂等 ≠ 去重**：幂等＝同一批重放结果不变；去重＝换资料不重复建卡。去重闸门放在幂等之前会把「重放」误当「重复」。
- **改契约要改断言**：四因子置信度上线后 `citation_contract` 仍断言旧 ×0.7 → 红。红项先查自己，别直接归「业务未实现」。
- **storage 根锚点**：`LocalStorage` 固定 `_default_local_root()`，服务与脚本必须同根；诊断先 `print(get_backend().root)`。
- **服务进程边界**：`start.py --restart` 的子进程当轮可用、下一轮可能被回收；判活连测 3 次，别信单次 curl。

---

## 6. 当前状态快照（2026-12-10 实测，全部可复跑）

| 项 | 数字 | 说明 |
|---|---|---|
| 知识点段 | 1222（5 份资料） | 全 `status=PENDING`、`action=PENDING`、`candidate_count` 合计 0 |
| 段已执行 | 0 | `applied_at` 非空 0 条 |
| 原文块 | 1220 | 仍存活，界面已不用，但质量体检/引文校验仍挂块上（双事实源） |
| 知识卡 | 3127 | 带 `source_span` 1826（58.4%），1301 张「有卡无据」 |
| 题目 | 2674 教材 / 46 AI / 16 人工 / 3 教师 | 练习册已批量入库 |
| 题-卡绑定 | 表不存在 | 题目前只绑知识点（`question_knowledge`） |
| 全量回归 | 216/217 | 唯一红 `verify_acceptance_a1_a42`＝业务缺口（DIAGNOSIS 无实现、主观题批量录分入口缺失），保留为产品待办 |

提交：`ac25172`(迁移) → `bb115bf`(后端32文件) → `d897f98`(前端9文件) → `fdd4dab`(脚本66) →
`93dec24`(文档38) → `700bf4b`(gitignore) → `e5475df`(55号方案)。

---

## 7. 下一步：`docs/tech/55-下一阶段优化方案.md`

定位：**不加新能力，只把已有能力接上电，并用教材侧判据钉死质量**。顺序不可颠倒：

- **P0 段动作点火**：1222 段跑一遍。先单任务（机械基础 C01-T01，约 24 段）抽检 30 段错≤1，再放量到 1222 段；
  `POST documents/{id}/apply/?limit=N` 分批应用，NEW 段 `source_span` 与段区间精确相等；UPDATE 用 `match_kb_entry` 复核命中≥90%。
  约 150 次模型调用、串行 40–60 分钟，按任务分批。★ 这是当前唯一硬断点，下游全在空转。
- **P1 块退场**：消双事实源。`grep -rn "KnowledgeSourceBlock" server/apps --include=*.py | grep -v migrations` 归零；
  质量体检/原文注入/引文校验改挂段；6 张块表 `_bak_` 归档不物理删。**先切读路径 → 归档写路径 → 归档表**。
- **P2 题绑卡与出处锁版本**：新增 `question_card_ref(question, entry, entry_version)`；卡升版本旧题标 `STALE_CARD` 进复核；支持跨知识点搜卡。
- **P3 教材侧质量量表**：6 条可判是/否（目标可测、段→任务归属、卡粒度≥70%一段一卡、同点标题重复率=0、任务覆盖、岗课赛证/思政映射），
  落地顺序 1→3→4→2→5→6。
- **不建议现在做**：向量检索（DeepSeek 无 embeddings，需另配供应商）、模型并行、`a1_a42` 两个业务缺口（另立专项）。
- 待用户拍板三项：放量按任务还是按资料（建议按任务）、块归档是否留 2 周观察期、P3 第 6 条是否做（需提供标准/证书名称）。
  ★ 用户明令：开发不问问题、按方案默认值自行拍板并在交付说明标注，做完自动跑全量验证 + 真实界面截图。

---

## 8. 工作方式约定（用户明令，必须遵守）

1. **全程不问问题、不打断开发**：遇到待拍板/默认值/选型，按方案默认值自行拍板，交付说明标注「已按默认值 X 执行」。
2. **开发完成必须真实界面截图验业务**：不能只凭单测/接口 200/类型检查宣布完成。固定做法：
   服务就绪 → 幂等造一条可连续演示的数据（记 id、可复跑）→ Edge 无头（`--remote-debugging-port=9222`）真实操作关键路径 →
   逐步截图 → 目视质检（空白/加载态/发白重拍）→ 编号整理成 `index.html` 画廊 + 全流程长图 → 交付。
   截图发现缺口当场修、类型检查后重拍。可复用脚本 `capture_demo_screens.js`（教师端五步）、`capture_student_screens.js`（学生端）。
3. **改完跑全量**：`python scripts/run_verify_all.py` + `cd web && pnpm typecheck && pnpm build` +
   `python server/manage.py makemigrations --check`；不许 `--no-verify`、不许把用例改成 `check(True)`、不许删断言。
   `pnpm build` 报 `node-safe-delete-shim` 挡 `emptyDir(dist)` 时用 `pnpm exec vite build --outDir .dist-check`。
4. **遵守 `AGENTS.md`**：界面文案删到刚好（删不动就重排布局，不靠加字兜底）；三方体检（用户/开发者/agent 同时变好且不破坏现有功能）；
   单一事实源、不静默降级、路径可达。

---

## 9. 文档与脚本索引

| 想找什么 | 去哪读 |
|---|---|
| 动手前硬约束 / 判据 / 修法 | `.workbuddy/memory/MEMORY.md`（索引）→ `PITFALLS.md`（判据全） |
| 业务口径（所有权/配图/真题库/一题多问） | `.workbuddy/memory/RULES.md` |
| 专题细则（框选/AI校对/配图分割/座位表/卷面预览/答案册/整题） | `.workbuddy/memory/TOPICS.md` |
| 环境排障（解释器/连库/端口/存储根/Docker/隧道/远程） | `.workbuddy/memory/ENV.md` |
| 两门课现状与重建 | `.workbuddy/memory/COURSES.md`；`docs/tech/44`–`50` |
| 技术文档总索引（55 份） | `docs/tech/README.md` |
| 缺陷编号与统一指标口径 | `docs/tech/14-缺陷登记册与统一指标口径.md` |
| 每日开发流水 | `.workbuddy/memory/YYYY-MM-DD.md`（10-19 → 12-10） |
| 验证脚本 | `scripts/run_verify_all.py` 及 `scripts/verify_*.py` |
| 截图画廊 | `artifacts/*/index.html`（各交付批次） |

---

**一句话收口**：平台主闭环、导入配图、阅卷、班级作业、权限、AI、知识库重建均已落地并上线；
当前唯一硬断点是 **1222 段还没判动作、没建卡**——按 55 号方案 P0→P3 顺序接手即可，先 P0 再谈其余。
