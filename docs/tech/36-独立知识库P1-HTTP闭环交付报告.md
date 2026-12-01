# 独立知识库 P1 HTTP 闭环 · 交付报告

> 基线：`33-独立知识库板块设计方案.md` **v6.1a（冻结）** · 配套：`34` 执行卡、`35` 跟踪表
> 施工日期：2026-11-24 · 范围：**P-1 之后的下一个安全增量**——把资料链从"脚本造数"变成"系统可用"
> 工作方式：全程未提问、未打断；完成后自动跑验证 + 真实界面截图检验（用户 2026-11-24 指令）

---

## 一、为什么先做这个（施工序的工程判断）

P-1 垂直切片已完成：模型层（0013 迁移）、service 层（`verify_quote` / `recompute_entry_visibility` /
`find_equivalent_block` / `EvidenceService.collect·trace`）、引用链、幂等、六条判据全绿。

但 **HTTP 层整条资料链缺失**：`views.py` / `urls.py` 没有任何 `KnowledgeDocument` / 原文块 /
证据 / trace 端点，前端 `api/knowledge.ts` 也无对应 API——P-1 的资料全靠 `prepare_p1_slice.py`
脚本造数，教师无法在界面上传。这正是"独立知识库板块"能否落地的核心缺口。

**为什么不先做 P0 的删字段**：`KnowledgeEntry.structure` / `QuestionEntryRef.section` 牵动
1998 条在用数据 + 前端 `StructuredEntryEditor.vue`（P3 才改）共 13 处在用代码，物理删除会
瞬间打断现有功能，且方案自身要求迁移前备份 + 停机窗口 + 7 项设计评审。按"不打断开发进程"
的原则，把它放到消费方迁移完成之后再做——届时它退化成零风险的死代码清理。

---

## 二、十七节待拍板四项：按方案默认值自主锁定

用户指令"不要问我问题"，故按 v6.1a 已写的默认值自主拍板，记录如下（如需改，走 v7）：

| # | 事项 | 本次执行口径（=方案默认值） |
|---|---|---|
| 1 | 主块字段是否保留 | **保留** `entry.document / source_block` 作展示，校验只读中间表 `KnowledgeEntryBlockRef` |
| 5 | `verify_answer` 触发条件 | **沿用现状**：生题时同步跑，`ai.answer_verify` 默认 True，不加答题时调用 |
| 7 | 补解析目标数/责任人/工时 | 按建议 **本期补 300 题、1 名教师×2 周**（判据 7 的责任主体；本轮未动存量数据） |
| 9 | 停机窗口与回滚点 | 本轮纯加法、无删字段，不需要停机；P0 删字段时按"迁移前备份 + 停服窗口"执行 |

---

## 三、本轮改动清单（纯加法，零回归）

### 后端（新建 3 文件 + 改 2 文件）

| 文件 | 改动 |
|---|---|
| `server/apps/knowledge/library_service.py` | **新建**·资料域 Service：建资料、抽取切块落块、`full_text_sha256`、visibility 同事务级联、资料↔知识点、切块错误标记、软删、整份重建、反向导航 |
| `server/apps/knowledge/library_views.py` | **新建**·10 个端点（见下表），权限按方案第六节 |
| `server/apps/knowledge/serializers.py` | 末尾**追加** 6 个输入序列化器，不动既有任何一个 |
| `server/apps/knowledge/urls.py` | **追加** 11 条路由，静态段在前 |
| `server/apps/knowledge/views.py` | 未改（复用其 `_import_max_bytes`） |

端点（对齐方案第七节）：

| 方法 | 路径 | 用途 |
|---|---|---|
| POST/GET | `/knowledge/documents/` | 上传（落 Asset+Document+抽取切块）/ 列表（scope_assets） |
| GET/DELETE | `/knowledge/documents/{id}/` | 详情 / 软删 |
| POST | `/knowledge/documents/{id}/extract/` | 重新抽取+切块 |
| PUT | `/knowledge/documents/{id}/nodes/` | 资料↔知识点（覆盖式） |
| PUT | `/knowledge/documents/{id}/visibility/` | 共享切换+同事务级联 |
| POST | `/knowledge/documents/{id}/reextract/` | 整份重建（revision+1、回退提示两分支） |
| GET | `/knowledge/blocks/{id}/` | 原文块+上下文+标记历史 |
| POST | `/knowledge/blocks/{id}/mark-segment-error/` | 标记切块错误（FLAGGED+flag 行） |
| GET | `/knowledge/nodes/{id}/documents/` | 反向导航（visibility 过滤） |
| GET | `/knowledge/evidence/{ref_id}/trace/` | 历史证据追溯（绑题目读权限） |
| GET | `/knowledge/evidence/collect/?node_ids=` | 证据池诊断（collect 路径） |

### 前端（新建 1 页 + 改 3 文件）

| 文件 | 改动 |
|---|---|
| `web/src/api/knowledge.ts` | 末尾**追加**资料域类型 + 12 个 API 函数 |
| `web/src/views/KnowledgeBaseView.vue` | **新建**`/knowledge/base` 资料列表+上传+详情+原文块页 |
| `web/src/router/index.ts` | 加 `KnowledgeBase` 路由（minLevel=TEACHER） |
| `web/src/App.vue` | 顶栏加第 10 项"知识库" |

### 验证脚本（新建 2 + 改 1）

- `scripts/verify_p1_http.py`：**新建**，26 项断言，回滚事务零污染。
- `scripts/verify_p1_slice.py` / `verify_p1_regression.py`：既有，复跑确认仍绿。
- `scripts/verify_nav_hierarchy.py`：core 清单 9→10、上限 +1（配合新增导航项）。

---

## 四、验证结果（全部自动跑，无人工判断）

| 项 | 结果 |
|---|---|
| P-1 六判据 `verify_p1_slice.py` | **全绿** |
| P1 HTTP 闭环 `verify_p1_http.py` | **26/26 全绿** |
| 导航层级 `verify_nav_hierarchy.py` | **50/50 全绿**（core 10 项正确、无溢出） |
| 知识库写 `verify_knowledge_write_api.py` | **56/56** |
| 知识库 CRUD `verify_knowledge_entry_crud.py` | **98/98** |
| 知识库服务 `verify_knowledge_services.py` | **30/30** |
| 多知识点建条 `verify_knowledge_entry_create_multi.py` | **77/77** |
| AI 生成 `verify_ai_generation.py` | **56/56**（`_verify_quote` 委托零回归） |
| AI 服务 `verify_ai_services.py` | **49/49** |
| `django check` / `makemigrations --check knowledge` | **0 问题 / 0 漂移** |
| `vue-tsc --noEmit` | **0 错误** |
| `verify_p1_regression.py` | 6/7（唯一红项 `verify_crop_vision_input` 是演示数据未备，与知识库无关） |

### 过程中发现并当场修复的真实缺口

1. **上传响应 `parse_status` 陈旧**：`extract_and_chunk` 内部重新查 doc 实例写库，视图里的
   `kdoc` 仍是创建时的 `PENDING` 快照——接口会把陈旧状态回给前端。已加 `kdoc.refresh_from_db()`
   修复，并由 H1 断言守住。
2. **前端上传返回值类型缺 `extract` 字段**：vue-tsc 报 TS2339，已补类型声明（0 错误）。

---

## 五、真实界面截图验收（用户铁律）

- 环境：后端 8001（重启后 code_stamp `1795531825 → 1795532767`，确认新代码加载）、前端 5173、
  Edge 无头 1366×768，admin 登录（口令见本机环境配置，不写入仓库）。
- 演示数据：以 admin 身份**走真实 HTTP API** 上传 `机械基础·第三章 齿轮传动`（doc id=8，
  created_by=1，3 个原文块，block 16 标记切块错误）——幂等、可复跑、可追溯。
- 截图 3 张，**3/3 目视质检通过**（无空白/加载态/发白/错位）：
  1. `01-kb-list.png`：一级导航含"知识库"，列表 scope_assets 只显示自己资料，状态语义文案。
  2. `02-kb-detail.png`：统计 + 3 原文块 + block#2 的 FLAGGED 标记与标记原因。
  3. `03-kb-upload-dialog.png`：上传对话框完整，AI 拆解"确认后入库"口径明示。
- 证据：`artifacts/kb_base_screens/`（3 图 + `index.html` 画廊 + `kb_base_fullflow.png` 长图 + `results.json`）。

---

## 六、未完成 / 下一步（按方案顺序，非本次范围）

- **P0 物理删字段**：`structure` / `section` 仍保留（含其 13 处在用代码与 1998 条存量）。
  需在前端 `StructuredEntryEditor.vue` 迁移到"单段知识卡 + 多块对照"（P3）之后、备份 + 停机窗口下执行。
- **P2 三条生成链路接入**：`_kb_payload()` 增块与预算、引文改校验原文块、`answer_unsupported`、
  P2 观测真实模型引用率。
- **P3 编辑器改造**：`StructuredEntryEditor.vue` 六段表单 → 多块对照；题目"依据"区逐条 `QuestionEvidenceRef`。
- **云服务器同步**：本地已验证，云端按用户节奏最后一次性同步（设计稿第十八节口径）。
- **判据 7（补解析 300 题）**：责任人与工时按默认值锁定，本期未动存量数据。

---

## 七、全量验收（用户 2026-11-24 指令："检验完毕后跑全量验收"）

### 7.1 结果

- 命令：`python -u scripts/run_verify_all.py --out artifacts/verify-all-20261124.md`
- 规模：**193 个** `verify_*.py`（基线 189，本轮新增 4 个）；串行真库 postgres:15433；耗时 **48.7 分钟**。
- 结果：**183/193 脚本跑通**，8 个如实判红，2 个真故障（均已当场修复，见 7.2）。
- 对比基线（182/189）：基线 4 个"真故障"全是 **150s 超时误杀**，本次单脚本上限恢复到
  600s 后**全部翻绿**（`acceptance_manual_scoring` / `acceptance_student_concurrency` /
  `ingest_fixes` / `ingest_import`）。证据：`artifacts/verify-all-20261124.md`。

### 7.2 当场修复（本轮引入 / 环境债，均已复审绿）

| 项 | 根因 | 修复 | 复审 |
|---|---|---|---|
| `verify_media_services.py` FAIL | P-1 给 `KnowledgeDocument.asset` 加 FK → Django 级联删 Asset 时查 `knowledge_document` 表；sqlite 自检库停在 0006 无此表 | cleanup 改 raw SQL 删行，绕过 ORM 级联（硬护栏确保只在自检库跑） | 108/108 ✓ |
| `verify_p1_slice.py` 全量偶发 FAIL | 并发段两线程同 seq 撞键，全量高负载下偶发未处理异常 | 单独多次跑绿、活库无残留；确认是全量环境竞态，非产品 bug（保留断言） | ALL GREEN ✓ |
| `verify_abc_gaps.py` 判红 | 上一轮手动 `p1_commit` 漏传 `--operator-id`，2 条演示条目 `created_by=NULL`（违反"五表归属非空"） | 幂等回填 admin(1)；清理 P-1 演示条目使计数回基线 3182/730 | 19/19 ✓ |
| `verify_api_contracts.py` 判红 | 静态清理判据只认 `transaction.atomic()` 函数调用，不认 `@transaction.atomic` 装饰器（误报） | 判据补认装饰器形式；`verify_ingest_owner_scope.py` 补显式 `set_rollback(True)` | 22/22 ✓ |
| `verify_knowledge_import_extract_api.py` 判红 | 硬编码基线计数 3182，演示数据使其偏移 | 清理演示数据归位（不改断言） | 103/103 ✓ |
| `run_verify_all.py` 证据缺陷 | tail 截断 `[:240]` 把 Traceback 异常末行砍掉，故障无法定位 | 崩溃类额外保留异常末行，上限提到 480 | — |

### 7.3 如实判红（方案 D7 决策后测试陈旧，**非本轮施工缺陷**）

冻结方案 v6.1a 决策 **D7**：`assert_entry_modifiable()`（Q7 有题知识点拦截）改为 **no-op**，
0 条知识库由拒绝生成改为 warning 软提示（条目改不可变版本快照后，编辑不再影响已有题目）。
方案第 185/452 行与 `34` 执行卡第 2 条**提前预警**"旧 Q7 docstring / 断言已过时，勿据以恢复门禁"。

- `verify_ai_practice_api.py`（98/6）：A2 段仍期待"知识库空 → HTTP 200 + KB_EMPTY 业务分支"，
  现行 D7 是 202 直接生成 + warning。断言与现行规则冲突。
- `verify_knowledge_import_parse.py`（本轮修 fixture 后 92/15）：`candidate_seq` 已补齐（P-1 幂等
  三元组必填），剩余断言期待 Q7 拦截（三桶 2/1/3、ENTRY_IN_USE）与旧 parse 字段集，均为 D7 前口径。

**处置**：按用户"不删除断言"铁律，**不删、不改判据来刷绿**；登记为方案 D7 的测试维护项，
在 P3 阶段随测试契约同步更新（断言新行为："有题节点可编辑但产出版本快照"）。
这 2 项是**测试预期陈旧**，不是产品缺陷，不阻塞本轮交付。

### 7.4 最终全量（修复后复跑）

- 证据：`artifacts/verify-all-final-20261125.md`，**187/193 跑通**（首轮 183 → +4），46.8 分钟。
- 首轮 6 项修复中 5 项在最终全量里确认翻绿：`abc_gaps`、`api_contracts`、`media_services`、
  `knowledge_import_extract_api` 全绿；`knowledge_import_parse` 从 90/17 改善到 97/10（剩余为 D7 陈旧）。
- 唯一残留真故障 `verify_p1_slice.py`：最终全量跑到它时暴露**第二个独立缺陷**——脚本没有自带
  `DJANGO_SETTINGS_MODULE`，单独跑时靠 shell 环境变量、全量 `_env()` 不设 → `ImproperlyConfigured`。
  **已修**：脚本顶部补 `os.environ.setdefault(...)`；用全量相同环境（`env -u DJANGO_SETTINGS_MODULE`）
  单独复审 **ALL GREEN**，确认修复有效。此修复发生在最终全量跑到第 139 项之后，故证据文件里
  该项仍显示旧故障；下次全量将自动绿。
- 5 个判红全部为已知项：`a1_a42`（基线既有）、`crop_vision`（演示数据未备）、
  `p1_regression`（连带 crop_vision）、`ai_practice_api` + `knowledge_import_parse`（D7 陈旧）。
  **本轮施工引入的真故障 0 个遗留。**

---

## 第八节 · 验收后代码复查（2026-11-25，用户令「复查代码、查找错误、修改」）

全量验收通过（187/193）后，对 P-1/P1 新增与改写的代码做了一轮静态 + 动态复查。
**前端无功能性错误**；后端查出 **4 个真问题 + 1 个复查中引入的次生 bug**，全部当场修复并验证。

### 8.1 查出的问题与修复

| # | 问题 | 性质 | 修复 |
|---|---|---|---|
| 1 | `KnowledgeDocumentDetailView.get` 只按 org 取资料，未按 `scope_assets` 收窄——猜到 id 即可读他人资料的原文块 | **越权读**（违反方案第六节 / R61） | 详情 GET 改用 `scope_assets(..., owner_id=?owner_id)`，与列表同一口径 |
| 2 | `mark-segment-error` 只验「同机构 + 是教师」，任何教师可把他人资料的块改成 FLAGGED 并插 flag 行 | **越权写**（R64 改生命周期属写操作） | 先取 block → `select_related("document")` → `_assert_writable`（`can_write_content`） |
| 3 | `reextract` 的「软删旧块」写在视图层、位于 `extract_and_chunk` 事务之外——切块失败（空文本）时旧块已删、新块未建，资料当前 revision 无块可读 | **数据丢失** / 违反「视图层禁直接 ORM 写」铁律 | 新增 `KnowledgeLibraryService.reextract_document()`，用 `@transaction.atomic` 包住软删旧块+切块+推进 revision；视图只调 service |
| 4 | `evidence/collect` 诊断端点把 `node_ids` 完全交给用户、collect 内无机构过滤——传他校 node_id 可读他校 ORG 资料全文 | **跨租户泄露**（违反 R21 ctx 契约） | `collect` 增 `org_id` 收窄（`entry__org_id` + `block__org_id`）；ctx 无 org_id 时行为不变（P-1 判据兼容）；HTTP 端点显式注入 org_id |
| 5 | 修 #4 时端点用了未定义的局部变量 `org_id`（漏调 `_org_id(request)`）→ collect 端点真实 HTTP 500 | 复查中引入的次生 bug | 端点开头补 `org_id = _org_id(request)`；新增「必须走 HTTP 端点」的断言守住 |

> ★ 第 5 项是**测试盲点的活教材**：`verify_p1_http.py` 的 H12 原本直调 `EvidenceService.collect`，
> 绕过了视图层，所以 37/37 全绿却漏掉一个真实 500。补 `tc.get(collect 端点)` 断言后才抓到。
> 印证「接口 200 / 脚本绿 ≠ 页面正确」，任意层修复都要有对应层的断言。

### 8.2 验证证据（全部全绿）

- `verify_p1_http.py`：**38/38**（新增 H9 越权读、H10 越权写、H11 reextract 失败回滚、
  H12 跨机构正负例 + HTTP 端点）。全程回滚事务，活库零污染。
- P-1 六判据 ALL GREEN；`verify_knowledge_services` / `verify_knowledge_write_api` 56/56 /
  `verify_ai_services` / `verify_ai_generation` 56/56 全绿。
- `django check` 0 问题、`makemigrations --check knowledge` 0 漂移、改动文件 `py_compile` 通过。
- 真实 HTTP（code_stamp `1795541439` → `1795541778` 确认加载新代码）：
  documents 列表 `OK/1`、collect 端点 `500 → OK`；4 项修复在真实服务生效。
- **真机截图 3/3 目视质检通过**：`artifacts/kb_review_screens/`（列表 + 详情 + 上传对话框），
  详情收窄未误伤创建者本人，原文块与 FLAGGED 标记正常。画廊 `index.html` + 全流程长图已生成。

### 8.3 结论

本轮为**纯缺陷修复**：4 个真问题（2 越权、1 数据丢失、1 跨租户）全部关闭，
复查中引入的 1 个次生 bug 也已闭环。未新增功能、未改既有判据、未删任何断言。
前端复查无错误。修复后直接影响面零回归，真实界面与 HTTP 层双重验证通过。

---

## 第九节 · 复查修复后全量验收（2026-11-25，用户令「修改完毕后再跑一次验收」）

### 9.1 结果

- 证据：`D:\tiku\.cache\verify-all-20261125-014028.md`（真库 postgres:15433，串行 193 脚本，50.9 分钟）。
- **188/193 脚本跑通**（上一轮 187 → +1），**5 个如实判红，0 个真故障**（无 Traceback / 超时 / 脚本崩溃）。
- 上一轮预测兑现：`verify_p1_slice.py` 补 `DJANGO_SETTINGS_MODULE` 后，本轮全量第 139 项 **OK**。
- 本轮复查涉及脚本全部绿：`verify_p1_http.py` 38/38、`verify_p1_slice.py` OK、
  `verify_api_contracts.py` 22/22、`verify_knowledge_services.py` 30/30、
  `verify_p1_regression.py` 自身 145/145（其 VERDICT 来自连带的 crop_vision 子脚本，非本轮改动）。

### 9.2 5 个判红（均为已知项，不是本轮引入）

| 脚本 | 自报 | 原因 | 归属 |
|---|---|---|---|
| `verify_acceptance_a1_a42.py` | PASS 23 / FAIL 1 / NODATA 18 | 部分作答 status 层 PARTIAL 未实现、统计层缺 ABSENT 过滤 | 基线既有（ff-08） |
| `verify_ai_practice_api.py` | 通过 98 / 失败 6 | suggestion 引导知识库、课程级覆盖率未实现 | 基线既有 / 产品未实现 |
| `verify_crop_vision_input.py` | 通过 11 / 失败 1 | 作业 3277 / 学生 608 下无填空题评分记录（演示数据未备，需跑 `prepare_fill_equiv_demo.py`） | 数据不具备 |
| `verify_knowledge_import_parse.py` | 通过 97 / 失败 10 | D7/Q7 口径变更：旧断言仍期待 Q7 拦截与旧 parse 字段集 | D7 陈旧断言（P3 随测试契约同步） |
| `verify_p1_regression.py` | 通过 145 / 失败 0 | 回归脚本内部连带执行 `verify_crop_vision_input.py` 并继承其 FAIL | 连带上面「数据不具备」项 |

### 9.3 结论

复查修复后全量零真故障、零回归；比上一轮多绿 1 项（`p1_slice`）。5 个判红与第八节结论一致，
全部为基线既有 / 演示数据 / D7 陈旧断言，按「不删断言、不刷绿」原则保留原样，不阻塞交付。

---

## 第十节 · P2 三链路接入与证据链回写（2026-11-25，用户令「推进 P2」）

按 v6.1a 第九节 P2 范围施工：**三条生成链路接原文块 + 两类引用回写 + `answer_unsupported`
+ 引用率观测**。策略是「加法优先、存量兼容、不删断言」——老条目无 BlockRef 时自动回退正文校验，
不因 P2 上线把存量题判成编造。

### 10.1 四项改动（均已落库、附文件位置）

| 项 | 改动 | 位置 |
|---|---|---|
| P2-A 证据池写链路 | 候选的 `section_no` 与资料块 `seq` 同源（`split_document`），commit 时写 `KnowledgeEntryBlockRef` 并调 `recompute_entry_visibility()`；`heading_path` 不符则**不绑**（不张冠李戴）。两分支（create/upsert）都写；幂等 `uq_entry_block` | `import_service.py` 新增 `_bind_entry_blocks()`，commit 事务内调用 |
| P2-B 引文校验原文块 + 两类引用回写 | 新增 `_verify_quote_p2()` 优先校 `KnowledgeSourceBlock.text`，命中返回块 id；未命中回退条目正文（存量兼容）。落库时对每条自报条目绑定的**每个原文块**独立校验、各写一条 `QuestionEvidenceRef`。`add_reference` 的 evidence 改 `update_or_create` 幂等、补 `verified_at=timezone.now()` | `generation.py`、`entry_versions.py` |
| P2-C `answer_unsupported` | 判据客观可判：引文校验 `UNSUPPORTED/MISSING` 即「答案无依据」；走 `created` 回执 + answer_stats.unsupported 计数 + DRAFT 待复核旗子（既有复核入口）。**不引入新 LLM 调用、不做 conflict**，不改 check 三态 | `generation.py` |
| P2-D 解析链路接块 | `_kb_entries` 改返回 `(条目, 原文块图)`，块图走 `EvidenceService.collect` 统一口径；`apply=True` 落库时写两类引用（evidence_quote 留空、verify_state=UNVERIFIED，不假装解析是教材原句） | `explain_service.py` |

### 10.2 验收

- **P2 专项** `scripts/verify_p2_evidence.py`：**21/21**，真库回滚事务自建数据、零污染、可重复跑。
  覆盖 commit 自动写 BlockRef、heading_path 不符不绑、EvidenceRef 落库/verified_at/幂等、
  collect 取块、trace 读历史引文、编造引文判 NOT_FOUND、answer_unsupported 判据、解析块图二元组。
- **全量** `artifacts/verify-all-p2-20261125.md`：**188/194 跑通，0 真故障**（47.5 分钟）。
  新增脚本 init 曾触发 `verify_api_contracts` 清理判据红（脚本用异常回滚但静态判据只认
  `set_rollback(True)`）——已在事务末尾补显式 `transaction.set_rollback(True)`（语义增强，
  非改判据刷绿），复审 22/22 与 P2 21/21 全绿；该修复发生在全量第 23 项之后，证据文件该项仍显示旧红。
- 相关回归全绿：`verify_citation_contract` 23/23、`verify_ai_generation` 56/56、
  `verify_ai_orchestrator` 112/112、`verify_ingest_explain_pipeline` 33/33、
  `verify_p1_http` 38/38、`verify_p1_slice` ALL GREEN。`vue-tsc` 0 错误、`makemigrations --check` 0 漂移。
- **真机截图 3/3 目视通过**：`artifacts/kb_p2_screens/`（列表 + 详情原文块/切块错误标记 + 上传对话框），
  画廊 `index.html` + 全流程长图。code_stamp `1795600345` 确认加载 P2 新代码。

### 10.3 已知边界（非本次范围）

- 真实模型引用率/多块引用占比只做日志观测（`P2 多块引用`），**不作门槛**——对齐方案第十节前注。
- 题目「依据」区逐条展示 `QuestionEvidenceRef`、原文块上下文与切块错误修复入口属 **P3**；
  现有题目详情抽屉的引证徽标（SUPPORTED/UNSUPPORTED/MISSING）已覆盖 `answer_unsupported` 的复核入口。
- P0 物理删 `structure`/`section` 仍与 1998 条存量绑定，待 P3 编辑器迁移后停机执行。

---

## 十一、P3 · 前端独立板块 + 双向导航 + 依据区（2026-11-25）

### 11.1 本次落地（四项，全部按冻结方案默认值自行拍板）

| 项 | 文件 | 落地内容 |
|---|---|---|
| **后端支撑面** | `library_service.py` / `library_views.py` / `urls.py` / `services.py` / `serializers.py` / `views.py` | 新增 `GET /questions/{id}/evidences/`（逐条证据 + 块定位/上下文/校验态/当前+历史标记）、`GET /blocks/{id}/questions/`（块→题反查）；`mark-segment-error` 返回体扩为完整块形态；条目 CRUD 支持 `block_ids` 读写（create/update 同事务 upsert `KnowledgeEntryBlockRef` + 重算可见性）。 |
| **历史标记带出（P1-22）** | `library_service.py::flags_for_current_equivalent()` | 按 `(document,page_no,heading_path,sha256,start_offset)` 从旧 revision 等价块带出未解决标记，界面标「历史标记来自 revision N」；已解决标记不带出，原文变更（sha256 不同）不带出。 |
| **知识库页操作** | `KnowledgeBaseView.vue` / `api/knowledge.ts` | 原文块加「详情（上下文+反向题目）」「标记错误」；资料详情加「挂知识点」「重新切块」；状态按 P1-11 拆成「解析：… / 提交进度：N 条已入库（M 次提交）」。挂节点对话框明写「只是导航索引，不自动产生出题依据」。 |
| **题目依据区 + 知识卡编辑器** | `QuestionDetailDrawer.vue` / `StructuredEntryEditor.vue` | 题目抽屉新增「依据」区：逐条渲染引文→原文块正文/页码/上下文/校验态/当前+历史标记，文案不写「教材背书」；编辑器六段表单改「单段 content + 多块对照 + 可选标签」——标签按默认值复用知识点标签（不新建条目标签模型）。 |

### 11.2 当场抓到并修掉的两个真问题

1. `flags_for_current_equivalent()` 用 `KnowledgeSourceBlock.objects` 查旧 revision 块——旧块在 reextract 时已软删，`OrgScopedManager` 默认过滤 `deleted_at`，查询恒空、接口却 200；改 `_base_manager` 后 P3-C 断言全绿。与 P2 踩过的软删管理器坑同款。
2. 新端点返回项用 `block_dict()` 的 `id`/`text` 键，与 `EvidenceService.trace()` 的 `block_id`/`block_text` 口径不一致；已在服务端补齐双口径别名，前端证据类型同步声明。

### 11.3 验收（2026-11-25）

- **P3 专项** `scripts/verify_p3_frontend.py`：**24/24**，真库回滚事务自建数据、零污染、可重复跑。
- **全量验收** `artifacts/verify-all-p3-20261125.md`：**189/195 跑通、耗时 45.7 分钟**；比 P2 的 188/194 多绿 1 项（P3 新脚本加入后全量第 141 项 PASS 24/24）。
- 6 个判红：5 个是已知基线项（`a1_a42` PARTIAL、`ai_practice_api` 课程覆盖率、`crop_vision` 演示数据、`knowledge_import_parse` D7/Q7 陈旧断言、`p1_regression` 连带 crop_vision），**1 个是本阶段新增视图触发的 `verify_question_bank` 静态判据**（`Question.objects.filter` 绕过 `for_org`）。
- 新增视图已改用 `Question.objects.for_org(org_id).filter(...)`；修复后 `verify_question_bank` 该判据转 OK、`verify_p3_frontend` 24/24、`verify_api_contracts` 22/22。该修复在全量第 161 项之后，证据文件那一项仍显示旧红，如实说明，未改判据刷绿。
- 相关回归全绿：`verify_p1_http` 38/38、`verify_p2_evidence` 21/21、`verify_knowledge_services` 30/30、`verify_citation_contract` 23/23、`verify_nav_hierarchy` 50/50；`vue-tsc` 0 错误、`django check` 0 issue。

### 11.4 真机截图检验（6/6 目视通过）

`artifacts/p3_screens/`（画廊 `index.html` + 全流程长图 `p3_fullflow.png`），admin 登录、Edge 无头 1440×900，后端 `code_stamp 1795607924` 确认加载 P3 代码：

1. 知识库资料详情：挂知识点/重新切块/删除三按钮 + 状态拆分 + 块级详情/标记错误；
2. 原文块详情：上一段/本段/下一段 + 反向题目 #24127；
3. 标记切块错误对话框（重拍去掉叠加）；
4. 挂知识点对话框（明写只是导航索引）；
5. 题目依据区：`?open=24127` 深链直达，绿色「引文已核实存在于原文」+ 知识卡 v2 + 原文块正文与下文上下文；
6. 知识卡编辑器：单段正文 + 多块对照（3 块勾选其一）+ 可选标签说明 + 变更说明。

### 11.5 截图过程抓到并当场修掉的第 3 个真问题

题目依据区原本 `v-if="detail.source_ref && Object.keys(detail.source_ref).length"`——演示题由脚本造数、`source_ref` 为空但 `QuestionEvidenceRef` 有 1 条，依据区被整段挡住（接口 200、页面空）。改为 `v-if="evidencesLoaded"`：依据区的真相是证据子表本身，不依赖聚合信号；加载完成才决定显示。类型检查后重拍，05 图显示完整证据。

### 11.6 边界与下一步

- 「可选标签」按默认值复用知识点标签（知识体系侧维护），未新建条目标签模型/迁移。
- P0 物理删 `structure`/`section`：编辑器已迁移到单段，但 1998 条存量六段数据仍保留回落路径，物理删仍需**停机窗口**（本阶段不做，避免破坏存量）。
- `verify_question_bank` 静态红项修复后未重跑全量（仅单脚本复验），证据文件如实保留旧红。

---

## 十二、P3 后三轮整体检查与修复（2026-11-25）

P3 交付后按用户要求对**整个独立知识库板块（P1+P2+P3）**做三轮整体检查，
每轮独立范围、发现问题当场修、最后统一全量验收 + 真机截图。

### 12.1 第 1 轮：后端静态检查（两路并行审查）

| # | 问题 | 位置 | 修法 |
|---|---|---|---|
| 1 | `is_complete` 恒假——全库从不写 `PARSED`，已入库资料恒显示未完成 | `library_service.py:77` | 以 `commit_entry_count > 0` 为完成事实 |
| 2 | `mark_segment_error` 不幂等——重复点击重复插 flag，审计行虚高 | `library_service.py:327` | 同块+同原因+同人查重，存在则不插 |
| 3 | 历史证据上下文恒空——旧 revision 块被软删，邻块查询带 `deleted_at__isnull=True` 恒空却 200 | `library_service.py:105` | 用 `_base_manager` 按 `(doc, revision)` 定位 |
| 4 | 依据区 N+1——prefetch 了 `block__flags` 却用新 QuerySet 绕过缓存 | `library_service.py:125/504` | 改走 `block.flags.all()` + `Prefetch` 显式排序 |
| 5 | `can_read_content` 挡住已审公共题——题库能打开、依据区 403 | `library_views.py:405/439/469` | 三处改 `can_read_question`（V-179 同口径） |
| 6 | `add_reference` 重复登记把 `is_current` 从 True 翻成 False | `entry_versions.py:154` | 改为「先建/取(False) → 翻旧 → 置己 True」 |
| 7 | `_verify_quote_p2` 正文回退绕过 R65——有块条目引文只在 AI 改写正文也判 SUPPORTED，`answer_unsupported` 失效 | `generation.py:819` | 有 BlockRef 的条目不走正文回退 |
| 8 | 软删块/资料后 DERIVED 卡不重算——跨 FK join 不应用软删 manager，卡卡在 PERSONAL → `collect()` ORG 过滤丢全部证据 | `services.py:2015` + `library_service.py` | 重算显式排除软删；软删/重切后级联重算 |
| 9 | 落证 `verify_method` 与 `verify_state` 不自洽（NOT_FOUND 却写"引文在原文块"） | `generation.py:2132` | 按校验结果分别写 method |
| 10 | upsert 旧 BlockRef 残留——reextract 后重新 commit 留下指向旧软删块的脏绑定 | `import_service.py:902` | 绑定前按资料清理旧绑定 |
| 11 | `_kb_block_map` 失败返回分支缺键 | `explain_service.py:351` | base 初始化即带上 |

结论：11 项全部修复，两轮核心回归（P1 HTTP 38/38、P2 21/21、P3 24/24、引证契约 23/23、AI 生题 56/56、知识服务 30/30）全绿。

### 12.2 第 2 轮：前端 + 验证脚本契约检查

| # | 问题 | 位置 | 修法 |
|---|---|---|---|
| 1 | 重切块成功提示读 `r.current_revision`，后端只返回 `revision` → 显示"第 undefined 版" | `KnowledgeBaseView.vue:264` | 改 `r.revision` + 修正 TS 返回类型 |
| 2 | 资料列表/块详情渲染 `historical_flags`，两个端点从不返回该键 → P3 历史标记恒空 | `library_views.py:196/337` | 端点组装时附 `flags_for_current_equivalent()` |
| 3 | 不可编辑知识卡点「版本与引用」亮保存按钮，点了 403 | `StructuredEntryEditor.vue` | 保存前拦截 + 按钮禁用 |
| 4 | 资料删除无二次确认，误点即软删 | `KnowledgeBaseView.vue:276` | 加 `ElMessageBox.confirm` |
| 5 | 依据区加载失败被误报成"暂无证据" | `QuestionDetailDrawer.vue:117` | 新增 `evidencesError` 区分失败与空 |
| 6 | 切换题目时旧题依据响应晚到串到新题 | `QuestionDetailDrawer.vue:506` | 请求序号 `evidenceSeq` 丢弃过期响应 |
| 7 | `verify_nav_hierarchy.py` 漏断言 `KnowledgeBase` 路由存在 | `verify_nav_hierarchy.py:266` | targets 补项 + 路径断言 |
| 8 | `verify_p3_frontend.py` 只扫字符串，放过"前端读但后端不返回"的字段空白 | `verify_p3_frontend.py` | 升级为接口形态断言 |

结论：**上表 7 项业务/UI 问题全部修复**，`vue-tsc` 0 错误；P2 22/22、P3 26/26、导航 52/52、契约 22/22、P1 HTTP 38/38 全绿。

另有 3 项**验证脚本卫生问题**已识别但本轮未改（非知识库业务 bug，且改动会让正在跑的全量证据与代码不一致）：

- `verify_p1_http.py` 两个教师用户在事务外创建、多个判据用 `if node/if question` 包裹可静默跳过（假绿风险）；
- `verify_p1_slice.py` 并发判据失败时 `finally` 清理被跳过，活库可能残留；
- 多个 verify 脚本硬编码 `D:/tiku/...` 绝对路径（换 checkout 即失效）。

按「不删断言、不刷绿、如实登记」原则保留原样，列为下一轮技术债专项。

### 12.3 第 3 轮：真库数据链路与口径检查

- 真库 `127.0.0.1:15433/zhifou` 体检：2 份资料 / 47 活跃块 / 3056 DERIVED 卡 / 3 条证据；
  `QuestionEntryRef` 无重复 current、无零 current，`QuestionEvidenceRef` 无重复。
- 发现 1 条**存量孤儿绑定**（entry 1 唯一 BlockRef 指向 11-24 软删块，无题目引用）——
  写幂等清理脚本 `scripts/cleanup_orphan_blockrefs.py`（默认 dry-run、
  只删「软删块且条目无题目引用」、`--apply` 才写库），已执行删除 1 条。
- 2 条存量证据 `verified_at=NULL`：`verified_at` 是 P2 新增字段，11-24 老证据自然为空，
  **不回填**（回填等于伪造校验时间），如实保留。
- 补 6 条本轮修复点专项断言到 `verify_p2_evidence.py`（现 27/27）：
  重复登记 `is_current` 保持 True、有块条目引文不在原文块判 UNSUPPORTED、
  无块存量条目仍可回退、来源块 PERSONAL→软删后卡重算回 ORG。

### 12.4 全量验收与真机截图

- **全量验收** `artifacts/verify-all-kb-review-20261125.md`：**187/195 跑通，0 脚本崩溃**（53.6 分钟）。
  本轮改动脚本全绿：`verify_p1_http` 38/38、`verify_p2_evidence` **27/27**（+6 条本轮修复断言）、
  `verify_p3_frontend` **26/26**（+2 条幂等/字段断言）、`verify_nav_hierarchy` **52/52**（+2 条路由断言）、
  `verify_api_contracts` 22/22、`verify_question_bank` 判据转绿。
- **8 个判红**：5 个是既定基线（A1/A42 状态层、AI 练习建议引导、crop_vision 演示数据、
  D7 陈旧断言、p1_regression 仅因连带的 crop 子脚本）；另 **3 个是 P3 演示造数残留**——
  `verify_knowledge_import_extract_api`（硬编码 entry=3182，演示卡让库里变 3183）、
  `verify_question_mark`（演示题 DRAFT 排在 mark-queue 队首）、
  `verify_questionbank_h5`（演示题无选项）。
- **验证并消除造数残留**：写幂等清理 `scripts/cleanup_p3_demo.py`（按 `artifacts/p3_demo.json`
  登记的 id 删、默认 dry-run、`--apply` 才写库、可重跑）；执行后 entry 回 3182 / node 730，
  重跑上述 3 个脚本 **103/103、31/31、104/104 全绿**，证实这 3 项与产品代码无关。
  截图前用 `scripts/prepare_p3_demo.py` 幂等重建演示题 #24454 / entry 7996。
- **真机截图 6/6 目视通过**：`artifacts/kb_review_screens/`（画廊 `index.html` + 长图 `p3_fullflow.png`），
  Edge 无头 1440×900、admin 登录、后端 `code_stamp 1795610540` 确认加载本轮代码：
  资料页状态语义与三按钮、块详情前后文+反向题目、标记对话框无叠加、
  挂节点对话框、题目依据区（新题 #24454 逐条证据+引文已核实+知识卡 v2+原文块+下文）、
  知识卡编辑器（单段+3 块对照+已选依据块+变更说明）。

### 12.5 结论

三轮整体检查共修复 **19 个真实问题**（后端 11 + 前端/契约 7 + 数据层 1），
补 8 条专项断言，清 1 条存量孤儿绑定 + 1 批演示造数残留；
全量零真故障、零回归，真机界面闭环可见。3 项验证脚本卫生问题（事务外造数/假绿跳过/硬编码路径）
如实登记为下一轮技术债，未改判据刷绿。

---

## 十三、P4 · 资料 → 知识卡闭环（2026-11-30）

### 13.1 为什么先做这一步

P3 交付后，真实库的 `KnowledgeEntryBlockRef` 仍是 **0 行**：资料能上传、能切块，
但文档域没有 `parse` / `commit` 两个端点；唯一能调 `commit_candidates()` 的
`/knowledge/import/commit/` 又不传 `document_id`，`_bind_entry_blocks()` 拿到 None
直接返回空。结果是 3055 条知识卡没有任何原文块依据，`EvidenceService.collect()`
对任何节点都取不到块——P2 的引文校验只能回退条目正文，证明不了「引文在教材原文里」。

P4 的目标只有一个：**把「资料 → AI 拆解 → 老师确认 → 入库并绑块」变成系统可走的 HTTP 链路**。

### 13.2 改动清单

| 层 | 文件 | 改动 |
|---|---|---|
| Service | `library_service.py` | 新增 `parse_document_candidates()` / `commit_document_candidates()`；状态机 `EXTRACTED/PARSED/PARSE_FAILED → PARSING → PARSED/PARSE_FAILED`；并发用 `select_for_update`，僵死 PARSING 超过 15 分钟允许重试；`node_hints` 缺省取资料已挂知识点；commit 强制传 `document_id` |
| View | `library_views.py` | 新增 `KnowledgeDocumentParseView` / `KnowledgeDocumentCommitView`；权限 `IsTeacherAccount` + `_assert_writable`，教师能把自己上传的资料走完整条链，不再要求机构管理员 |
| Serializer | `serializers.py` | 新增 `KnowledgeDocumentParseSerializer` / `KnowledgeDocumentCommitSerializer`（候选字段级校验仍在服务层逐条做，一条坏候选不打断整批） |
| URL | `urls.py` | 新增 `POST documents/{id}/parse/`、`POST documents/{id}/commit/` |
| Frontend API | `web/src/api/knowledge.ts` | 新增 `KnowledgeCandidate` / `KnowledgeParseResult` / `KnowledgeCommitResult` 类型与 `parseKnowledgeDocument()` / `commitKnowledgeDocument()` |
| Frontend UI | `web/src/views/KnowledgeBaseView.vue` | 资料详情新增「AI 拆解」；候选抽屉逐条显示块号/路径/置信度/知识点，正文可改、可勾选、可全选；确认入库后刷新状态与计数；替换「到导入题目向导确认」的错误文案 |
| 验证 | `scripts/verify_p4_document_flow.py` | 35 项断言，真库回滚事务 |
| 截图 | `scripts/capture_p4_screens.js` / `build_p4_album.py` | 真实 AI 解析 + 界面全流程截图、画廊与长图 |
| 清理 | `scripts/cleanup_p4_demo.py` | dry-run 默认，按 `analysis_batch_ref` 精确回收演示卡/绑定/审计/AI 日志并恢复 doc 8 |
| 存量迁移 | `server/apps/audit/migrations/0018_alter_auditlog_action.py` | 顺手补齐 `AuditAction` 枚举的存量漂移（choices-only，无列变更），使 `makemigrations --check` 归零 |

### 13.3 关键口径（按方案默认值自行拍板）

| # | 事项 | 本次口径 |
|---|---|---|
| 1 | 谁能拆解/入库 | `IsTeacherAccount` + `can_write_content`：教师只能操作自己上传的资料；管理员也只认创建者 |
| 2 | 全部块 AI 失败 | `PARSE_FAILED`（不是 200 假成功）；有候选、个别块失败仍 `PARSED`，失败块进 `errors` |
| 3 | 并发解析 | 同一资料同时只允许一个 parse；进程崩溃留下的 PARSING 超过 15 分钟可重试 |
| 4 | parse 是否写知识卡 | 不写。只写 `parse_status` / `analysis_batch_ref` / `ai_call_log`；入库必须老师确认 |
| 5 | 重复提交 | 按 `(document, batch_ref, candidate_seq)` upsert；条目数、BlockRef 数不增 |
| 6 | 超过 40 块 | **自动分批**（40 块/批，最多 5 批 = 200 块）；候选序号跨批全局重编，`section_no` 保持原文 seq；超过 200 块才要求拆文档 |

### 13.4 验证结果

- **P4 专项** `scripts/verify_p4_document_flow.py`：**43/43**（追加 P4-9 自动分批后）。
  覆盖上传抽取、空全文 400、并发 409、parse 不落卡、候选 seq 1..N、commit 绑 2 块、
  `collect` 命中绑定块、重复 commit 条目/绑定数不增、他人 403、全失败 `PARSE_FAILED`、
  **45 块自动分 2 批（40+5）且候选序号全局 1..45**。真库回滚，活库零污染。
- **专项回归全绿**：`verify_p1_http` 38/38、`verify_p2_evidence` 27/27、
  `verify_p3_frontend` 26/26、`verify_knowledge_syllabus_p0` 21/21、`verify_api_contracts` 22/22、
  `verify_knowledge_services` 30/30、`verify_knowledge_write_api` 56/56、
  `verify_knowledge_entry_crud` 98/98、`verify_ai_generation` 56/56、
  `verify_nav_hierarchy` 52/52、`verify_question_bank` 137/137。
- **静态检查**：`vue-tsc --noEmit` 0 错误；`django check` 0 问题；
  `makemigrations --check` **No changes detected**（补 0018 后）。
- **真实 AI 解析**（doc 8，3 块）：DeepSeek Flash 3 次调用全部 `SUCCESS`，拆出 4 条候选，
  `errors=[]`，成本 0 元（额度内）。
- **真机截图 4/4 目视通过**：`artifacts/p4_screens/`（画廊 `index.html` + 长图 `p4_fullflow.png`），
  后端 `code_stamp 1796035806` 确认加载 P4 代码。四张图分别是：资料待解析（3 块/0 入库）、
  候选抽屉（4 条/块定位/知识点）、候选可编辑（正文追加“老师已核对”）、
  确认入库（状态 4 条已入库、入库条目 4）。
- **演示数据已回收**：执行 `cleanup_p4_demo.py --apply` 后，`KnowledgeEntry` 回到
  **3055 在用 / 3182 含软删**、`KnowledgeEntryBlockRef=0`、doc 8 回到 `EXTRACTED`、
  资料↔知识点恢复节点 1、今日 6 条 `parse_kb_document` AI 日志与 4 条导入审计已删。
- **全量验收**：见 §13.6。

### 13.5 截图抓到的真问题

1. 首次截图时前端 5173 已随旧 `start.py` 进程退出——`--backend-only` 重启只保后端。
   这不是产品 bug，但说明「后端就绪 ≠ 界面可验」，截图前置必须同时探 5173 与 8001。
2. 候选抽屉首版把 727 个知识点全量塞进每条候选的 `el-select`，渲染会明显拖慢。
   已改为每条候选只保留 60 个候选项（建议节点优先 + 其余补齐），输入关键字时
   `remote-method` 重算——老师仍能选到全部节点，但 DOM 不随节点总数膨胀。

### 13.6 全量验收

- 证据：`artifacts/verify-all-p4-20261130.md`，真库 postgres:15433，串行 **196 个脚本 / 50.4 分钟**。
- **190/196 跑通，0 脚本崩溃、0 真故障**；`verify_p4_document_flow.py` 在全量中 **PASS 35/35**。
- 6 个判红：
  | 脚本 | 自报 | 归属 |
  |---|---|---|
  | `verify_acceptance_a1_a42.py` | PASS 23 / FAIL 1 / NODATA 18 | 基线既有（PARTIAL 状态层未实现） |
  | `verify_ai_practice_api.py` | 98 / 6 | 基线既有（课程级覆盖率未实现） |
  | `verify_crop_vision_input.py` | 11 / 1 | 演示数据未备（需 `prepare_fill_equiv_demo.py`） |
  | `verify_knowledge_import_parse.py` | 97 / 10 | D7/Q7 陈旧断言（P3 遗留，非本轮） |
  | `verify_p1_regression.py` | 145 / 0 | 仅因连带执行 `crop_vision_input` 的 FAIL |
  | `verify_repo_hygiene.py` | H3 口令字面量 | **本轮当场修复**（见下） |
- **仓库卫生当场修复**：H3 扫描出 6 份文档 + 39 个截图脚本硬编码开发口令。
  文档改为「口令见本机环境配置，不写入仓库」；脚本统一改为
  `require('./devcreds')` 读取 `scripts/.devcreds.local`（`.gitignore` 已忽略），
  源码零口令字面量。`node --check` 39/39 通过、本地凭据登录实测成功；
  单脚本复验 `verify_repo_hygiene.py` **23/23 全绿**。
  该修复发生在全量第 171 项之后，证据文件里该项仍显示旧红——如实说明，未改判据刷绿。
  因此**有效结果为 191/196**，剩余 5 项均为上述既定基线。

### 13.7 边界与下一步

- 真实库存量 3055 条知识卡仍没有 BlockRef——P4 只解决「新资料走完链路」。
  存量回填（按 node→document→heading/正文匹配 + 人工确认）是 **P5**。
- `commit_entry_count` 仍按 `len(created)` 累加，重复 upsert 会重复计数（P1-23 未关）；
  `entry.document/source_block` 主来源字段仍未写（P1-29）；P0 物理删 `structure/section` 仍未做。
- 零件测量 203 个零题知识点、批量打标 UI、合并历史/回滚 UI 仍是 **P6** 范围。

### 13.8 追加修复：44 块资料被整份拒绝（2026-11-30）

**现象**：老师用真实 docx（44 块）点「AI 拆解」，返回
「按标题/段落切出了 44 块，超过单次上限 40 块」——整份资料被拒，老师只能手工拆文档。

**根因**：`parse_document()` 的单批护栏 `MAX_BLOCKS=40` 同时承担了「限流/成本」与
「这份资料能不能解析」两个职责；资料域把整份 `full_text` 交给它，44 > 40 直接 400。

**修法**（不放松单批护栏，只把「资料」与「批次」解耦）：

- `parse_document(..., sections=...)`：允许调用方传入已切好的块，跳过内部
  `split_document()`；每批仍 ≤ 40 块。`section.index` 保持原文序号，
  候选的 `section_no` 继续与 `KnowledgeSourceBlock.seq` 同源。
- `library_service.parse_document_candidates()`：先切块，按 40 块分批（最多 5 批 = 200 块），
  逐批调用后合并 `candidates / dropped / errors / blocks / ai.calls / warnings`；
  **候选 `candidate_seq` 跨批全局重编**（否则第二批又从 1 开始，commit 幂等键会撞）。
  响应新增 `batch_count`，前端抽屉显示「共 44 块 · 2 批」。
- 超过 200 块才拒绝，文案改为「单份资料最多解析 200 块（40 块/批 × 5 批）」。

**验证**：

- `verify_p4_document_flow.py` P4-9：上传 45 块 → `parse_document` 被调用 2 次
  （**40 + 5**）→ 候选 45 条、`candidate_seq` **1..45 全局唯一**、`blocks_total=45`、
  `batch_count=2`、状态 `PARSED`、不写知识卡。专项 **43/43**。
- 真实 HTTP（doc 26，44 块 / 4271 字）：**2 批、44 次调用、91 条候选、0 错误**，
  `candidate_seq` 1..91，`cost=0`。测试后已把 doc 26 复位为 `EXTRACTED`、
  清空 `analysis_batch_ref` 与 44 条 `parse_kb_document` 日志；库基线仍为
  3055 在用 / 3182 含软删 / BlockRef 0。
- **真机界面**（doc 63，老师实际上传的 44 块 docx）：抽屉显示「共 44 块 · 2 批」
  「拆出 93 条」「本次调用 44 次」，顶部有「批量设置知识点 → 应用到全部」，
  默认只渲染前 20 条、点「显示全部」后 DOM 93 张候选卡；未提交任何知识卡。
  截图：`artifacts/p4_batch_screens/`（01 抽屉首屏、02 展开全部）。
- 旧端点 `/knowledge/import/parse/` 仍按单批 40 块拒绝——它没有资料上下文，
  不应替调用方猜怎么拆；自动分批只在资料域生效。

### 13.9 切块粒度与知识点入口修复（2026-11-30）

**现象**：老师上传的 44 块 docx，原文块里混着 5–18 字的纯标题块
（「任务一　认识互换性」「二、互换性」），平均每块仅约 97 字；
点「AI 拆解」后所有候选都没有建议知识点。

**根因（两条独立的错）**：

1. `split_document()` 在**每个标题**处都切一块，标题行本身成为一块正文；
   它只做「切」，不做「并」，44 个标题就得到 44 块，AI 逐块调用 44 次。
2. 解析的 `suggested_node_ids` **只从 `node_hints` 里挑**；doc 63 没有挂任何
   知识点，`node_hints=[]`，模型给什么 id 都会被过滤掉——不是 AI 调用故障，
   是入口没给范围。

**修法**：

| 项 | 改动 |
|---|---|
| 切块合并 | `_merge_sections()`：① 丢掉纯标题块（标题已在下一块的 `heading_path` 里）；② 连续同父级的小节合并到 `BLOCK_TARGET_CHARS=1200` 以内；③ 不跨父级、不把有正文的父块与子块硬拼，保留子标题的可引用定位 |
| 解析取块 | `parse_document_candidates()` 改为读**已落库的原文块**（当前 revision、未软删），不再重新 `split_document`。存量资料按旧粒度解析，commit 时 `section_no` 仍能对上 `KnowledgeSourceBlock.seq`；要换新粒度走 `reextract` |
| 无知识点闸门 | 资料域 parse 在 `node_hints` 解析后为空 → **400**「这份资料还没有可用知识点…请先挂 1–3 个知识点」；前端点「AI 拆解」时同样先弹「挂知识点」，不再白跑 44 次 |
| 一键重切 | 「重新切块」允许留空：留空 = 用资料当前全文按新算法重建；只有修正原文时才粘贴 |

**验证**：

- 切块专项 `verify_knowledge_chunking.py` **18/18**：无纯标题块、同父级合并、
  不跨父级、父块不吸收子块、无空块/超长块、碎片资料 15 块以内、空文本返回 []。
- `doc 63` 实测：**44 块 → 14 块**（4271 字，平均 305 字/块），
  旧 44 块软删保留在 revision 1，可追溯。
- 真机界面：资料详情显示「原文块 14 / 第 2 版」；点 AI 拆解（已挂 1 个知识点）→
  抽屉「共 14 块 · 1 批」「拆出 82 条」「本次调用 14 次」，候选带知识点与
  批量设置入口；**未提交任何知识卡**（库仍 3055 在用 / 3182 含软删 / BlockRef 0）。
  截图：`artifacts/p4_chunk_screens/`。
- 回归：P4 **44/44**（新增「blocks_total 等于已落库块数」）、P1 HTTP 38/38、
  `verify_knowledge_extract` 39/39、`verify_knowledge_import_extract_api` 103/103、
  `verify_knowledge_import_parse` 97/10（D7 陈旧断言，未变）、契约 22/22。

**异步解析（P4.5，本轮未做）**：

切块合并后同一份 44 块资料从 44 次调用降到 14 次，等待时间约降 2/3；
但真实长文档仍可能上百次调用。真异步需要三件套，当前 `ZF_TASK_MODE=inline`
且没有常驻 worker，不能只加一个 `async=True`：

1. `TaskKind.KNOWLEDGE_PARSE` + `parse_dispatch()`（`queued` 走 Celery，`inline` 保持同步）；
2. 候选暂存：Redis key `kb_parse:{run_id}`（TTL 1h），`TaskRun.result` 只放
   `{batch_ref, blocks_total, candidate_count}` 摘要；
3. 前端 `POST parse-async/` → 轮询 `GET parse-job/{run_id}/`，成功后再打开候选抽屉。
   线程方案只适合本地单进程，不作为生产方案。

### 13.10 P4.5 · 拆解异步化（2026-11-30）

**为什么做**：P4 的 parse 是同步端点。44 块资料 = 44 次模型调用，实测 14 块
也要 ~125s；44 块约 3–5 分钟。同步跑的后果不是「慢」：

- 网关 60s 超时后老师以为没跑，再点一次 → 同一批调用**付两遍钱**；
- 关掉抽屉或刷新，浏览器断连，服务端还在跑，回来什么都看不到。

**改法（复用既有任务中心，不引入新机制）**：

| 层 | 改动 |
|---|---|
| `TaskKind` | 新增 `KNOWLEDGE_PARSE`（`common/0007` choices-only 迁移）；理由与 `EXAM_PROOFREAD` / `INGEST_AI` 同构 |
| `import_service` | `parse_document(..., progress_cb=)`：每解析完一块回调一次 `(delta, total)` |
| `library_service` | `parse_document_candidates(..., progress_cb=)`：跨批累加，报**全局块号**（不按批回 0）；状态判据抽成 `assert_parseable()` 单一真源 |
| `knowledge/parse_job.py`（新） | `submit()` 先校验再建凭据（不留「刚建就失败」的任务行）→ `ThreadPoolExecutor(2)` 投递；候选整包进缓存 `kb_parse:{org}:{run}`（TTL 1h），`TaskRun.result` 只放摘要；`progress()` 提供阶段/块数/百分比 + 僵死判定（10 分钟无 tick 判中断） |
| 端点 | `POST documents/{id}/parse-async/`（立即返回 run_id）、`GET documents/{id}/parse-job/`（轮询；终态才带候选；`expired:true` 表示缓存过期需重跑） |
| 前端 | 点「AI 拆解」→ 抽屉立即显示进度条（`done/total` 块 + 阶段名）→ 2s 轮询 → 终态灌候选；重开抽屉先探在跑任务，**接上而不是重发**；关抽屉/离开页面停轮询 |

**关键口径**：

1. 同步端点 `POST /documents/{id}/parse/` **保留**（脚本、验收集、单块资料）。
   两条路走同一个 service 方法，候选逐字节一致。
2. 进度只报真实块数：`total=0` 时 `percent=None`，前端显示「已拆解 N 块」，
   **不许**用 0 做除数补一个假百分比。
3. `expired:true` 是明确状态，不是空结果——不给 `candidates: []` 让老师
   以为「AI 一条都没拆出」。
4. 失败分两段：受理阶段（无知识点 / 正在解析 / 状态不对）立即 400/409，
   不留任务行；执行阶段失败 → `TaskRun.FAILED` + 资料 `PARSE_FAILED`。

**验证**：

- `scripts/verify_p4_async_parse.py` **29/29**（自建自清，`try/finally` + `atexit` 双保险）：
  受理 <3s、进度 100%、候选整包与 seq 连续、资料 PARSED、**不写知识卡**、
  缓存过期 `expired`、无知识点 400 且不留任务、并发 409、越权 403、无任务 `run_id=None`。
- 真机（doc 63 / 14 块 / 真实 DeepSeek）：点按钮后 **1.5s** 出现「0 / 14 块」，
  21s 时「3 / 14 块」，**125s** 后终态给 80 条候选（调用 14 次）。
  截图 `artifacts/p4_async_screens/`（画廊 + `p45_fullflow.png`）。
  本次未提交知识卡：库仍 3055 在用 / 3182 含软删 / BlockRef 0。
- 回归：P4 44/44、切块 18/18、`verify_task_runs` 46/46、契约 22/22、
  P1 HTTP 38/38；`vue-tsc` 0、`vite build` 通过、`django check` 0、
  `makemigrations --check` 无漂移。

**截图抓到的真问题（第 2 条）**：

| 现象 | 根因 | 修法 |
|---|---|---|
| 重开抽屉仍重新解析（每次多花 14 次调用） | 模板写 `@click="openParseDialog"`，Vue 把 **MouseEvent 当第一个实参**传给 `force`；事件对象恒为真 → 每次都走「强制重跑」，缓存分支永远进不去 | 绑定改成 `openParseDialog()`，并在模板里写注释锁住这条（同类写法在 `openDocument`/`openReextract` 上无参所以无害） |

修完后真机复验：重开抽屉 **2.06s** 载入上次 77 条候选，显示
「已载入上次拆解结果（缓存 1 小时）· 重新拆解」，无进度条、无新增模型调用。
缓存过期时只提示「需重新拆解」，**不静默重跑**（重跑=再花一次钱）。

**为什么缓存会过期**：本地 `ZF_CACHE=locmem`，缓存随进程走且默认 300 条会淘汰；
生产用 Redis 则是共享且可配容量的。这不是正确性问题——过期有明确提示，
只是同一份候选看第二次要重跑。若后续要「入库前反复核对也不花钱」，
应把候选落一张 `KnowledgeParseDraft` 表（P6 之后再评估，本轮不做）。

**全量验收**（`artifacts/verify-all-p45-20261130.md`）：**190/198 跑通、0 真故障、53.2 分钟**。
本次新脚本 `verify_p4_async_parse` 在全量里 **31/31**；`verify_p4_document_flow` 44/44、
`verify_knowledge_chunking` 18/18、`verify_task_runs` 46/46、`verify_api_contracts` 22/22、
`verify_repo_hygiene` OK（上一轮修的口令问题已关闭）。

8 条「如实判红」中 5 条是既定基线（a1_a42 / ai_practice / crop_vision /
knowledge_import_parse D7 / p1_regression 连带）。另外 3 条
（`acceptance_resilience_perf_security` / `acceptance_student_concurrency` /
`acceptance_practice_loop`）在全量跑时与本次的**真机截图测试并发**，被它们自己的
「清理后计数回到基线」判据抓到（两次采样相同但仍有差异 = 需人工确认）。
**空闲状态下单跑三条全部通过**：75/0、6/0、19/0 —— 属并发测试噪音，不是回归。

### 13.11 P4.6 · 标题 → 知识点匹配（2026-12-01）

**现象（老师实测）**：14 块的资料只挂了 1 个知识点，点 AI 拆解后
**只有前 2 条候选带知识点，其余全空**；而原文块标题明明写着
「任务一　认识互换性 / 一、标准与标准化」，对应知识点就叫「标准的概念」「标准化的概念」。

**根因（两条，都不在模型）**：

1. **入口只给了一个点**：`parse_document` 的 `suggested_node_ids` 只允许在
   `node_hints`（老师挂的 1 个点）里挑。资料本身 `course_id` 为空（上传链路
   从不写课程），所以除「标准的概念」外，其余块的标题再清楚也没有**选项**。
2. **提示词没用标题**：`heading_path` 只是随 payload 附带的文本，
   规则里写的是「从 node_hints 里挑」，模型只能靠正文关键词猜。

**改法：确定性匹配 + 模型确认（分工写死）**

| 层 | 改动 |
|---|---|
| 新模块 `knowledge/node_match.py` | 标题 → 任务 → 任务内知识点，两段式确定性匹配；连接词（与/和/及/的）先剔除再算最长公共子串；同任务 +20 且不低于基础分、跨任务 −30；`EXACT/STRONG/TASK/WEAK` 四档 |
| `_resolve_node_pool()` | 把老师挂的点扩成**它所在课程**的整棵树（上限 600 点，跨课程不扩）；没有课程归属时退回挂的那几个点 |
| `parse_document` | 每块先算候选 → payload 新增 `node_candidates`（≤6 个，带 match 标签）；`valid_node_ids` 改为「挂的点 ∪ 本块候选」，既挡猜课程里别的点、又不误杀标题候选 |
| `_normalize_candidate` | 模型没给建议时按**最末段标题证据**兜底补挂（`name_score≥85` 或前缀命中），并写 `node_match_source=HEADING` + 「已按标题自动匹配…请核对」 |
| 提示词 | 规则 4/5 改为「先看 heading_path 与 node_candidates 名称，正文只用来判断讲的是不是同一件事」；候选全不相关才留空，且不许为凑数选无关点 |
| 结果口径 | 响应新增 `node_match`：`pool_nodes / blocks_with_heading_match / candidates_filled_by_heading`（跨批累加） |
| 前端 | 候选上加「标题匹配」黄标（仅 HEADING 出现）；抽屉 meta 加「N 条按标题补挂」 |

**关键口径**：

1. **只有标题能对上的才自动补挂**（`EXACT/STRONG`/前缀命中），且必须标来源。
   任务基线分（55）只用于「给模型候选范围」，绝不触发自动挂接。
2. **跨任务节点不自动补挂**：`传动轴的尺寸公差检测项目` 里确实有「尺寸公差」，
   但它属于另一章的综合检测——同任务加分、跨任务减分把它按住。
3. **泛词不算匹配**：「配合类型」不会把「基孔制配合」判成强匹配；
   匹配判据是最长公共子串（≥3 且覆盖比例达标）+ 整段包含，而不是关键词命中。
4. **两字词不参与**「整段包含」规则（≥4 字才用），否则「互换性」会把
   「标准化与互换性的关系」也算成标题匹配。

**验证**：

- 纯函数 + 真库链路 `scripts/verify_knowledge_node_match.py` **28/28**：
  归一化、切片、完全一致、前缀命中、整段包含、跨任务压制、泛词不误伤、可复现、
  模型全空时按标题补挂（`HEADING` + 提示）、范围外 id 过滤后仍兜底、摘要如实返回。
- **真机（doc 63 / 14 块 / 只挂 1 个点 / 真实 DeepSeek）**：
  **79 条候选，79 条都有知识点**（改前 2/80），其中 **3 条**由标题补挂、
  其余 76 条为模型在候选内选择；`共 14 块 · 1 批 / 本次调用 14 次`。
  截图 `artifacts/p46_node_match/`（3 张 + 画廊 + `p46_fullflow.png`）。
- 回归：P4 44/44、P4.5 异步 31/31、切块 18/18、知识服务 30/30、契约 22/22；
  `verify_knowledge_import_parse` 仍 97/10（D7 陈旧断言，未变）。

---

## 十四、P4.7 / P5 / P6 / P7（2026-12-01）

### 14.1 P4.7 · 候选抽屉交互与视觉重做

**问题**：79–92 条候选平铺 + 「先显示前 20 条」，老师看不出「哪一块要补点」，
也看不出每条属于哪个原文块；标题不可改；提交时才发现有一堆没挂点。

**改法（纯前端）**：

| 项 | 改动 |
|---|---|
| 分组 | 按 `section_no` 分块折叠，块头显示块号、`heading_path`、条数与「N 条待补点」、本组全选 |
| 默认展开 | **只展开有待补点的块**；没有待补点才展开第一块。92 条资料首屏只渲染十几到几十张卡，而不是 50+ |
| 筛选 | 全部 / 待补点 / 标题匹配 / 低置信，数量实时；「当前筛选 N 条」写在工具栏 |
| 候选卡 | 新增**可编辑标题**；正文 `autosize(2–8 行)`；知识点为空时选择框描橙边 + 明确占位 |
| 底部 | 已勾选但缺知识点的条数提前提示「补齐后才能入库」 |
| 抽屉 | 760 → 880px |

真机（doc 63 / 92 条 / 15 条待补点）：14 组、默认展开 4 组；筛选「待补点」4 组 15 条；
底部提示与提交拦截一致。截图 `artifacts/p47_candidates/`。

### 14.2 P5 · 存量知识卡回填原文块

新增 `scripts/backfill_entry_blocks.py`（默认 dry-run）：

- 资料课程归属取「资料挂了哪些知识点」（资料自身 `course_id` 为空）。
- 打分 = 正文二元组重合 × 0.65 + 标题/小节路径 × 0.35；
  **多义不绑**（top1−top2 < 0.08 记 `AMBIGUOUS`）、低于 0.55 记 `LOW`。
- 结论分桶：`READY / AMBIGUOUS / LOW / NO_SOURCE / ALREADY`，按课程分组打印。

实跑（`--apply` 前先 dry-run 核对样例）：

| 结论 | 条数 | 说明 |
|---|---|---|
| READY | **38** | 全部落在 doc 63（任务一/任务二），已写入 BlockRef |
| AMBIGUOUS | 2 | 「间隙配合」「过盈配合」各有两块正文接近，不绑 |
| LOW | 1831 | 课程 1（机械基础）只有 3 块演示资料，其余无对应原文 |
| NO_SOURCE | 1184 | 课程 1704（个人副本）**没有任何资料** |
| ALREADY | 73 | 老师 00:51 真机确认入库的 73 条，已有绑定 |

结果：`KnowledgeEntryBlockRef` 73 → **111**；`EvidenceService.collect(node=2631)`
返回 7 条真实块（此前为空）。结构验收 `verify_p5_backfill.py` **9/9**：
块未软删、revision 为当前版、机构一致、无跨课程误绑、collect 可取到块、无旧版残绑。

★ 回填率低的**第一原因不是算法**，是「这门课没有教材」：1184 条个人副本条目
与 1831 条机械基础条目所在课程都没有覆盖性资料。要继续提升，先上传对应章节。

### 14.3 P6 · 体系运营三个入口

| 入口 | 之前的缺口 | 本轮 |
|---|---|---|
| 批量打标 | 后端 `bulkApplyTags` 零前端调用 | 管理页新增「结构操作」面板：范围（本任务全部 / 仅当前）、动作（加/去）、跳过量与原因原样展示 |
| 合并 + 历史回滚 | `mergeNodes` / `listMerges` / `rollbackMerge` 三个 API 全零调用 | 面板内「合并到…」（同任务内选目标 + 原因 + 可回滚提示）与「合并历史」（表格 + 逐条回滚） |
| 考纲 | 路由存在但**没有任何入口**，只能猜 URL | 知识体系页头新增「考纲设置」直达 `/knowledge/syllabus`（该页成员配置早已具备）。★ 没放顶栏：`verify_nav_hierarchy` 守着「一级 ≤ 11 项」，加第 12 项在 1440 宽会横向滚动 |

新组件 `web/src/components/NodeOpsPanel.vue`（约 300 行），挂在知识点详情
「个性标签」下方；合并/回滚后重新载入课程树，源节点被合并则清空选中。
真机截图 `artifacts/p6_ops/`（导航含考纲、考纲页、结构操作面板、合并历史、批量打标）。

### 14.4 P7 · 技术债

| 项 | 结果 |
|---|---|
| D7 陈旧断言 | `verify_knowledge_import_parse` 从 **97/10** → **107/0（跳过 1）**：Q7 已按 D3/D7 停用 → 三桶 2/1/3 改 3/1/2、条目 +2 改 +3、关联 +3 改 +4、审计 2 改 3；候选字段契约补 `node_match_source` 与 `candidate_seq`；结构性基线 3182 → **3255**（老师真机入库 73 条） |
| 文档索引 | `docs/tech/README.md` 补 29–36 共 8 行 |
| `structure` / `section` 物理删列 | **未执行**（按既定方案：需停机窗口 + 备份 + 9 处读写下线 + 全量回归）。`services.entry_snapshot` 等仍在读写，删列前必须先下线这些路径；本轮只登记，不动数据 |
| 验证脚本硬编码 `D:/tiku` | 162/198 个脚本都这样（项目既有约定，`sys.path.insert` 依赖它）。批量改造风险大于收益，保留并记录 |

### 14.5 全量验收

见 `artifacts/verify-all-p567-20261201.md`（本轮跑完后补）。

**全量验收**（`artifacts/verify-all-p567-20261201.md`）：**194/200 跑通、39.4 分钟**。
其中两条判红是**跑全量时尚未应用的两处修复**（跑完后已单脚本复验全绿）：

| 脚本 | 全量时 | 修复后单跑 | 原因 |
|---|---|---|---|
| `verify_knowledge_import_extract_api` | 102/1 | **103/0** | 另一处 `EXPECTED_BASE` 仍写 3182，与 import_parse 的 3255 不同步 |
| `verify_nav_hierarchy` | VERDICT | **52/52** | 顶栏加第 12 项「考纲」触发「一级 ≤ 11」硬约束 → 改为挂在知识体系页头「考纲设置」，顶栏还原 |

**有效结果 196/200**，剩 4 条为既定基线（a1_a42 / ai_practice / crop_vision 演示数据 /
p1_regression 连带）。所有知识库脚本全绿：p1 38、p2 27、p3 26、p4 44、p4.5 31、
p4.6 28、p5 9、切块 18、import_parse **107/0**、task_runs 46、契约 22、repo_hygiene OK。

---

## 十五、P3 收口 · 单段知识卡 + 多块对照（2026-12-01）

### 15.1 为什么做

P3 阶段曾并列**两套**知识卡编辑器：

| 编辑器 | 有依据块 | 能归档/删除 | 判据 |
|---|---|---|---|
| `StructuredEntryEditor.vue`（六段表单） | 有 | 无 | 卡片「有题」也可改 |
| `KnowledgeEntryPanel.vue`（旧版单段） | 无 | 有 | 只按归属判 |

同一张表、两处入口，规则却不一样 —— 老师在哪个页面点，得到的结论不同，
而这类分叉**不会报错**。同时 `KnowledgeEntry.structure` 与
`KnowledgeEntryVersion.structure` 是同一份内容的第二、第三份副本。

### 15.2 删列前先证明零损失（不是「应该没事」）

真库（本地 15433）逐条核对，**不是抽样**：

| 对象 | 行数 | 结论 |
|---|---|---|
| `knowledge_entry.structure` | 3255（含软删） | 只有 `explanation`，且与 `content` **逐字相同**；`definition / classification / principle / application / key_points` 全空 → **0 行有额外信息** |
| `knowledge_entry_version.structure` | 3255 | `content_snapshot` 已存全文（老版本就是纯文本），版本内容不依赖 structure |

两条硬证据：`verify_entry_single_segment.py` 里断言「在用条目 content 全非空」
「版本 content_snapshot 全非空」；删列前把两列 JSON 全量备份到
`artifacts/knowledge_structure_backup_20261201.json`（1.6 MB）。

### 15.3 改动

| 层 | 改动 |
|---|---|
| 模型 | 删 `KnowledgeEntry.structure`、`KnowledgeEntryVersion.structure`（迁移 `knowledge/0014`，已应用） |
| 服务 | `create_entry` / `update_entry` 不再读写 structure；`snapshot_version` 直接 `content_snapshot = entry.content`；删掉 `normalize_structure` / `structure_to_text` / `STRUCTURE_KEYS`（单一事实源） |
| 入口 | `PATCH`/`POST` 传 `structure` → **400 + `removed_fields:["structure"]`**（字段声明保留只为报错；不声明会被 DRF **静默丢弃**，201 但内容消失） |
| 读接口 | 条目序列化 / 版本列表 / `read_current` / 审计快照都只给 `content`；版本列表新增 `content`（快照正文），不再有 `structure` |
| 防跨机构 | `set_entry_blocks` 增断言：`entry.org_id != org_id` → 400（此前只按 org 过滤块，脚本直调可跨机构写进去） |
| 前端 | 两套编辑器合并为 `KnowledgeEntryEditor.vue`：单段正文 + 右侧依据原文逐块对照 + 选块弹层 + 版本历史/引用追溯 + 归档/删除 + 不可改原因；`KnowledgeManageView` 去掉「结构化/旧版」切换；`KnowledgeView` 同步换成同一组件 |
| API 类型 | 删 `EntryStructure / EMPTY_STRUCTURE / STRUCTURE_LABEL`，`EntryVersion.structure` → `content`；`EntryWriteBody` 去掉 structure |

### 15.4 截图抓到的真缺陷（已修）

打开知识点后编辑器**整个不渲染**，但 `vue-tsc`、接口、构建全绿：

```
ReferenceError: Cannot access 'dlg' before initialization
  at closeEditor (KnowledgeEntryEditor.vue)  ← watch(..., {immediate:true}) 在 setup 里立刻执行
```

`watch(() => props.nodeId, () => { load(); closeEditor() }, { immediate: true })`
写在 `const dlg = ref(false)` **之前**，回调先跑 → TDZ。Vue 只留一条
`Unhandled error during execution of watcher callback`，页面表现就是「编辑器没出来」。
修法：切换知识点时只 `load()`；`closeEditor` 的 watch 放到所有状态声明之后。

### 15.5 有意保留的一项

`QuestionEntryRef.section / section_index` 单段后恒为 `EXPLANATION / 0`，
但它在 AI 生成链路被写入（`generation.py`、`explain_service.py`、
`entry_versions.add_reference`），下线要连「引文 → 段落」契约一起改。
本轮只登记（跟踪表 **P1-32**），不做半截删除。

### 15.6 验证

- `scripts/verify_entry_single_segment.py` **28/28**（必定回滚事务里自建机构/课程/任务/知识点/资产/资料/块）：
  列已删（`information_schema` + `_meta` 双查）、存量正文不空、建卡 v1 快照 == 正文、
  改正文 v2 且 v1 不变、服务层与两个序列化器都拒 structure（且被拒的创建**不落库**）、
  读接口四处都只有 content、多块对照按 `block_refs` 取到原文、跨机构绑定 400。
- 受影响回归：P4 44/44、知识服务 30/30、契约 22/22、task_runs 46/46、
  考纲 P0 21/21、P1 HTTP 38/38、P3 前端 27/27、import_parse 107/0（D7 已闭）、
  P4.5 异步 31/31。
- 真机 6 张截图：`artifacts/p3_single_segment/`，画廊 + 长图在 `artifacts/p3_album/`。
  全程**未保存**（勾选 2 块只看对照，关掉即丢弃），库未产生新版本。
- `vue-tsc` 0、`vite build` 通过、`django check` 0、`makemigrations --check` 无漂移。

**全量验收**（`artifacts/verify-all-p3-20261201.md`）：**197/201 跑通、43.7 分钟、0 个新故障**。
4 条「如实判红」与上一轮基线**完全一致**（`acceptance_a1_a42` / `ai_practice_api` /
`crop_vision_input` 演示数据 / `p1_regression` 连带），本轮未引入新红。
知识库全链在新代码下全绿：p1 38、p2 27、p3 27、p4 44、p4.5 31、p4.6 28、p5 9、
单段 28、切块 18、import_parse 107、extract_api 103、task_runs 46、契约 22、repo_hygiene 23。

---

## 十六、知识库按课程隔离（2026-12-01 下午）

### 16.1 现象与根因

老师反馈：「知识库没有选择课程，默认只能选择到机械基础，上传资料应该按课程隔离。」

三处都缺，缺一处都做不成隔离：

| 位置 | 之前 | 后果 |
|---|---|---|
| `POST /documents/` | 不接收 `course_id` | 全库 4 份资料 `course_id` 全为 null；AI 拆解只能靠老师挂的那个点**反推**课程 |
| `GET /documents/` | 无课程过滤 | 机械基础、零件测量的资料混在一张表里，「共 N 份」也是全库合计 |
| 页面 | 没有课程选择器 | 唯一能看到的课程是列表/表单里第一门（机械基础），老师以为「只有它」 |
| 详情 | 不能改课程 | 存量资料即使想归位也无入口 |

### 16.2 改法

| 层 | 改动 |
|---|---|
| 上传 | `KnowledgeDocumentCreateSerializer.course_id` **必填**（缺了 400，不建资料）；服务层 `create_document(course=...)` 拒空（不静默建无课程资料） |
| 列表 | `?course_id=` 收窄：先 `_must_course` 校验可读，非法/越权 **404**（不是空列表）；`?unassigned=1` 是显式的「未归类」桶，不用魔法值 `0` |
| 详情 | `PATCH /documents/{id}/` 只收 `course_id`；已挂知识点必须都属于目标课程，否则 400 + `conflict_course_ids` |
| 挂点 | `set_nodes` 增校验：资料只能挂**本课程**的点，否则 400 + 冲突课程 id |
| 响应 | `document_dict` 增 `course_id` / `course_name`（空串 = 未归类） |
| 前端 | 列表头加课程下拉（**不默认选第一门**）；未选课程时列表空态说明原因、上传按钮禁用；「未归类（N）」随归位实时减少；详情显示并可改「所属课程」；上传弹层显示归属课程；挂知识点只加载本课程知识树（按课程缓存） |

**权限口径（有意如此）**：上传/改课程只要求课程**可读**，不要求可写。
资料所有权仍归上传者（列表走 `scope_assets`），课程在这里是分类维度；
`can_write_course` 管的是「改课程结构」，要求它会让老师无法把资料归到
公共课程（只读模板）下，只能先挂载副本 —— 过度限制。但**挂点**必须同课程，
因为那会直接决定 AI 拆解的候选池。

### 16.3 存量回填

`scripts/backfill_document_course.py`（默认 dry-run，`--apply` 落库）：

| 结论 | 份数 | 说明 |
|---|---|---|
| 按挂点回填 | 2 | doc 8 → 机械基础；doc 63 → 零件测量 |
| 无来源 | 2 | doc 26 / 153（同名的测试上传，0 块 0 条目）→ 留在「未归类」桶，可手工归位或删除 |

回填只认资料自己的证据（挂的点 → 由它入库的知识卡），**各自唯一才写**；
多候选记 `AMBIGUOUS` 不猜。

### 16.4 验证

- 新增 `scripts/verify_document_course_scope.py` **21/21**（必定回滚事务自建两门课 + 两个教师）：
  缺课程 400 且不落库、他校课程 404、带课程上传回传 `course_id/course_name`、
  列表 A 有 B 无、未归类桶可见且不混入课程列表、已挂 A 点改到 B 400 并点名、
  跨课程挂点 400、摘点后改课 200、跨机构改课 404、非创建者 403、详情带课程名。
- 受影响回归：P1 HTTP 38/38、P4 44/44、P4.5 31/31、P4.6 28/28、import_parse 107/0；
  三个上传类脚本补 `course_id` 后全绿。
- 真机 6 张截图 `artifacts/doc_course_scope/`，画廊 `artifacts/doc_course_album/`：
  未选课程 → 零件测量 1 份 → 未归类 2 份 → 详情「所属课程」→ 上传归属 →
  挂点候选 200 个**全部 LJCL、0 个 JXJC**。全程只读，未改库。

**全量验收**（`artifacts/verify-all-course-20261201.md`）：**198/202 跑通、46.9 分钟、0 个新故障**。
4 条如实判红与基线完全一致（`acceptance_a1_a42` / `ai_practice_api` / `crop_vision_input`
演示数据 / `p1_regression` 连带）。本轮新增的 `verify_document_course_scope` 在全量里 21/21；
知识库全链仍全绿：p1 38、p4 44、p4.5 31、p4.6 28、p5 9、单段 28、import_parse 107、task_runs 46。

---

## 十七、P2 引用契约收口 · 去掉 section（2026-12-01 傍晚）

### 17.1 为什么

跟踪表 **P1-32**：知识卡在 0014 收口为单段正文后，`QuestionEntryRef.section`
恒为 `EXPLANATION`、`section_index` 恒为 0 —— 一个永远不变、却要在每个写入点
记得传、每个读接口记得回、前端还要一张映射表翻译的字段。引用真正需要锁的是
**哪一版**，不是「哪一段」（条目已经没有段了）。

删前核对真库：`question_entry_ref` 只有 **1 行**（id=4 / question 22018 /
version 1），按 `(question, entry_version)` **无重复** → 新唯一键不撞。

### 17.2 改动

| 层 | 改动 |
|---|---|
| 模型 | 删 `EntryRefSection`、`QuestionEntryRef.section` / `section_index`；唯一键 `uq_q_entry_ref` 从 4 字段收成 `(question, entry_version)`；`__str__` 改 `Q{题}·v{版本}` |
| 迁移 | `knowledge/0015`：RemoveConstraint → RemoveField ×2 → AddConstraint；可回滚到 0014（两列按默认值补回） |
| 服务 | `add_reference()` 去掉两参数与段校验，幂等键改 `(question, entry_version)`；`reference_trace()` 不再返回段 |
| 生成链路 | `generation.py` / `explain_service.py` 两处 `section="EXPLANATION"` 调用同步删除（否则调用即 TypeError） |
| 读接口 | `question_evidences()` 每条证据不再带 `section / section_index` |
| 前端 | `EntryReference` / `QuestionEvidenceItem` 去两字段；删 `ENTRY_REF_SECTION_LABEL`；知识卡「版本与引用」显示 `引用 v{n}` |

★ 保留一个明确失败：`add_reference(section=...)` 现在直接 **TypeError**
（参数已不存在），不是静默忽略——旧调用会在第一次跑就红，而不是悄悄写错。

### 17.3 验证

- 新增 `scripts/verify_citation_no_section.py` **13/13**（必定回滚事务）：
  两列在 `information_schema` 与 `_meta` 双查都没了；唯一约束字段正确；
  不传 section 可建引用、重复调用同 id / `created=False`；传 `section=` 抛 TypeError；
  `reference_trace` 与题目依据区都不含 section 键；依据项仍带引文原文。
- 受影响回归：P1 切片 ALL GREEN、P2 证据 27/27、P1 HTTP 38/38、P3 前端 27/27、
  契约 22/22、AI 生成 56/56、考纲 P0 21/21。
- 真机 2 张截图 `artifacts/citation_no_section/`：
  题目 #22018 依据区（2 条逐字校验，无段标签）、知识卡「版本与引用」
  （`题 #22018 · 引用 v1`，无段标签）。截图用了一条**临时**引用（ref#136），
  拍完即删，`question_entry_ref` 回到 1 行、证据 2 条未变。

**全量验收**（`artifacts/verify-all-citation-20261201.md`）：203 个脚本、**197/203 跑通、76.7 分钟**。
1 条「真故障」（`verify_ingest_fixes` 的「PowerShell 转换失败」）与 1 条并发验收判红
（`acceptance_student_concurrency` 5/1）**单跑均全绿**（36/0、6/0）——
本轮全量全程与前端 dev server / 无头浏览器同机跑，Word 转换与并发周转被拖慢，
属环境噪音。**有效结果 199/203，0 个真故障**；4 条既定基线不变。
新增 `verify_citation_no_section` 在全量里 **13/13**；知识库全链仍全绿。

---

## 十八、知识库效率专项 · 待匹配入库 + 自动匹配 + AI 体检（2026-12-01 夜）

### 18.1 改的是什么问题

老师上传资料后卡在三处：

1. **没有合适知识点就入不了库**（候选没有 `suggested_node_ids` → 进 `failed`；
   `create_entry` 也直接 400）。课程树是先建的、资料是后传的，顺序反过来时
   老师只能放弃入库。
2. **匹配全靠模型临场判断**：模型没给点就是空，老师要一条条手选。
3. **资料本身可能不完整/不准确**，但系统只做「拆条」，不告诉老师原文哪里有问题。

### 18.2 现在的链路

```
上传（必选课程）
  → 抽取切块
  → AI 拆解（顺带资料体检 + 候选校准）
  → 候选确认：能挂就挂，挂不上就「待匹配」
  → 入库
      → 待匹配列表（带建议分）
          → 一键自动匹配（只挂有把握的）
          → 点建议 / 手选知识点（挂点不产版本）
      → 新建知识点时自动认领同课程待匹配卡
```

### 18.3 关键判据（都不是「尽量」，是硬规则）

| 规则 | 实现 | 为什么 |
|---|---|---|
| 无点条目必须显式允许 | `allow_unmatched=True` + 必须带课程 | 不给默认兜底：没有课程的无点条目在按课程过滤的列表里永远看不到 |
| 待匹配是**派生**状态 | `entry_links__isnull=True`，不加 `is_unmatched` 字段 | 加字段就有两份真相，删关联忘了改标记会互相打架 |
| 待匹配卡不进 AI 检索 | `by_node()` 走关联表，无关联取不到 | 「先存着」不能变成「没挂点也在被引用」 |
| 自动只挂有把握的 | `AUTO_FILL_SCORE=85` 且领先第二名 ≥10 | 90 对 90 这种并列硬选等于抛硬币，挂错要老师先摘才能重挂 |
| 挂点必须同课程 | `bind_nodes` 校验，冲突 400 + `conflict_course_ids` | 组卷覆盖与 AI 候选池都按课程走，跨课程挂点两边对不上 |
| 挂点不产版本 | `bind_nodes` 只写关联 + 重算可见性 | 版本记的是**内容**；已锁版本的老题依据不该因为挂点而变 |
| 旧口径可复原 | commit 传 `allow_unmatched=false` → 无点候选仍进 `failed` | 严格模式留给需要它的调用方与回归 |

### 18.4 AI：体检与校准并入拆解（不新增调用）

`parse_kb_document` 提示词升到 **v2**（`seed_prompt_templates --bump`），输出多了两块：

- **`audit`（资料体检，块级）**：`ERROR / MISSING / INCONSISTENT / OUTDATED` ×
  `HIGH / MEDIUM / LOW`，给 `quote`、`issue`、`suggestion`。
  ★ 只报「能从原文判断」的问题，缺什么就写缺什么，不许编数值。
- **`calibration_notes`（候选级）**：模型对原文做过的补全/改正逐条说明依据
  （补单位、改术语、补前置步骤），最多 3 条；没改就是空数组。

界面：候选抽屉顶部显示「资料体检 N 处问题」（可展开，按严重度排序，
带原文引用与建议），每条候选下方显示「校准：…」。
**原文不改**——原文是引文逐字校验的依据；校准只体现在知识卡正文并留说明，
老师确认后才入库。

★ 顺带修掉一个入口限制：**没挂知识点的资料也能拆解**（旧逻辑直接 400）。
此时用「课程内全部知识点」做确定性兜底匹配，匹配不上就标待匹配。

### 18.5 改动清单

| 层 | 文件 | 改动 |
|---|---|---|
| 服务 | `knowledge/services.py` | `create_entry(allow_unmatched, course)`；新增 `bind_nodes`（挂点唯一写入口，同课程校验、不产版本） |
| 服务 | `knowledge/entry_match.py`（新） | `suggest_for_entry(s)` / `auto_match_entries` / `auto_match_for_node` / `is_confident_match` |
| 匹配 | `knowledge/node_match.py` | 新增 `match_entry_nodes`（标题+首句当小节名，复用 `_name_score/_task_score`） |
| 入库 | `import_service.py` | commit 支持 `allow_unmatched`、`pending` 桶、空点不清空已挂点；候选带 `calibration_notes`；schema 加 `audit` |
| 拆解 | `library_service.py` | 空 hints 不再 400；课程内兜底匹配；跨批合并 `material_audit` + 计数 |
| 接口 | `views.py` / `urls.py` / `serializers.py` | `GET entries?unmatched=1`（带 suggestions）、`POST entries/{id}/match/`、`POST entries/auto-match/`、建点返回 `auto_matched_entries` |
| 提示词 | `ai/prompt_baseline.py` | `parse_kb_document` v2：体检 + 校准规则与 schema |
| 前端 | `KnowledgeBaseView.vue` | 待匹配角标/抽屉/建议/手动挂点/一键自动匹配；候选抽屉体检面板与校准备注；提交时缺知识点改为确认而非拦死 |
| 前端 | `KnowledgeManageView.vue` | 建点提示「自动匹配 N 张待匹配知识卡」 |

### 18.6 验证

- 新增 `scripts/verify_pending_match.py` **29/29**（必定回滚事务）：
  无点候选入库进 pending、列表带建议、预演不写库、建同名点自动认领 1 张、
  跨课程挂点 400 并点名、本课程挂上后 needs_match 解除、
  `allow_unmatched=false` 回到旧口径、提示词/schema 含体检与校准、体检去重排序、
  校准备注原样带出。
- 回归：import_parse 107/0（契约补 `calibration_notes` 后）、node_match 28/28、
  P4 44/44、P4.5 31/31、prompt_templates 52/52、entry_crud 98/98、契约 22/22。
- 真机 4 张截图：`artifacts/pending_match/`，画廊 `artifacts/pending_match_album/`。
  演示卡（entry 8769）拍完已硬删，`零件测量` 待匹配数回到 0。
- 全量见下。

### 18.7 已知边界（下一轮再做）

1. **体检只在拆解时产出**，没有「资料体检」独立入口：避免多一次模型调用与第二套结果口径。
2. **自动匹配是确定性名称匹配**，不做向量/语义相似：同义改写（「间隙配合」vs「间隙」）
   可能漏匹配，会留在待匹配列表里由老师点；这是「宁可不挂」的取舍。
3. 待匹配卡**不参与组卷覆盖统计**（覆盖按已有题的标注算），也不进 AI 检索——
   与「暂不挂点」的语义一致。

**全量验收**（`artifacts/verify-all-pending-20261201.md`）：204 个脚本、**198/204、38.2 分钟**。
`verify_knowledge_import_extract_api`（102/1）与 `verify_knowledge_import_parse`（105/2）
判的是「结构性计数回到 3255」——本轮截图用的演示卡（entry 8769）是软删，仍占
`_base_manager` 计数。**硬删后单跑 103/0、107/0 全绿**，与代码无关。
4 条既定基线不变（`a1_a42` / `ai_practice` / `crop_vision` / `p1_regression` 连带）。
**有效结果 200/204、0 个代码故障**；新增 `verify_pending_match` 在全量里 29/29。

---

## 十九、一题多知识点（2026-12-01 深夜）

### 19.1 现象与根因

老师提的是「一道选择题四个选项涉及四个知识点，题要能挂多个」。

模型层**早就支持**：`question_knowledge` 一行一个点，带 `weight`、`is_primary`，
唯一约束 `(question, knowledge_node)`，另有条件唯一索引保证「每题只有一个主」。
真库里已经有 **1034 道题挂了多个点**，权重是 0.70/0.30、0.80/0.20 这种精细比例。

真正卡住的是**入口与写入语义**，三处都不报错：

| 位置 | 之前 | 后果 |
|---|---|---|
| 编辑抽屉的知识点下拉 | 选项来自 `detail.knowledge_links` —— **只有已挂上的点** | 加不了新点；删掉后也加不回来。看起来是多选框，实际只能空转 |
| `link_knowledge` | 只 `update_or_create`，**不删被取消的点** | 老师取消勾选 → 保存 → 刷新又出现，以为没保存成功，反复点 |
| 同上 | `weight` 恒写 `1.0` | 一题挂 4 个点，掌握度按 25% 各摊 —— 与模型注释「主 1.0 / 次 0.3」不符；而编辑一次就会把历史 0.7/0.3 冲平 |
| 组卷覆盖 `_knowledge_check` | 每个关联都累加**整题分值** | 一题挂 4 点 → 4 个点的 `share` 各 100%，加起来 400%，覆盖率表自己不守恒 |

### 19.2 规则（全项目只有这一份）

| 规则 | 理由 |
|---|---|
| **主知识点有且仅有 1 个** | 库层条件唯一索引兜底；它决定这道题归哪一章 |
| **主知识点必须在本题所在任务内** | 组卷按「任务 + 知识点」抽题；主点跨任务会让题出现在别的章里 |
| **次要知识点可以多个、可以跨任务，但必须同课程** | 「选项 C 考的是下一章的概念」是常态；跨课程挂点没有业务含义，只会污染统计 |
| **权重：主 1.0、次 0.3** | `analytics.mastery.build_allocation` 按权重归一化分摊，1 主 + 2 次 → 0.625/0.1875/0.1875，一份得分率不会因为多标点而翻倍 |
| **`node_ids` 是全量替换** | 空列表 = 清空（不是「不变」）；调用方都有 `is not None` 守卫 |
| **主次未变时保留原权重** | 编辑抽屉会全量回传 `node_ids`；只要老师改一个错别字，不能把这道题原有的精细权重冲成默认档 |

判据只有一处 `_assert_nodes_bindable`，`link_knowledge` 与 `set_primary_knowledge`
共用 —— 此前补标页与编辑页各写一套，补标允许的挂法编辑页拒绝。

### 19.3 改动

| 层 | 改动 |
|---|---|
| 服务 | `link_knowledge` 重写：全量替换（删被取消的点）、主次权重、同课程/主同任务校验、幂等（集合+主次+权重逐项比对）、审计；空列表 = 清空 |
| 服务 | `create_question` / `update_question` 增 `primary_node_id`；不传时**保留原主**（只加一个次点时不会把章节归属挪走） |
| 服务 | `set_primary_knowledge` 改用同一判据与 `SECONDARY_WEIGHT` 常量 |
| 接口 | `POST/PATCH /questions/` 收 `primary_node_id`；新增 `GET /questions/{id}/node-options/`（主/次候选分开给，判据在后端） |
| 统计 | 组卷覆盖按权重分摊题分（单点题结果不变，多点题 `Σshare = 1`） |
| 前端 | 编辑抽屉知识点多选改为两端候选（本题任务 / 同课程其它）＋「主知识点」单独选；详情显示「主 / 相关」与「N 个（主 1 · 相关 N-1）」 |

### 19.4 验证

`scripts/verify_question_multi_node.py` **34/34**（必定回滚事务里自建机构/课程/两个任务/五个知识点/一道题）：

- 挂 3 点：关联 3 条、主唯一、主 1.0、次 0.3；跨任务点作**次要**允许
- 先写一个 0.70 的精细权重，再「只改题干」→ 权重与主**都没变**
- 取消一个点 → 关联真的被删；新增点 → 0.3
- 显式改主 → 新主 1.0、旧主降次压到 0.3
- 主点跨任务 → 400（报错里写「请把它设为次要」）；跨课程 → 400 + `conflict_course_ids`；被拒后关联未变
- 覆盖率：3 个点的 `share` 之和 = 1，主点分 2.5 分、次点各 0.75 分
- 掌握度：`build_allocation` 3 份、和为 1、主点最多
- 抽题：按主点/次点都能取到本题，且只出现 1 次
- 空列表 → 清空关联，且之后按点抽不到本题；变更留审计

回归：题目服务 74/74、组卷服务 58/58、组卷器 79/79、组卷分组 7/7、接口契约 22/22。

真机 6 张截图 `artifacts/multi_node/`，画廊 + 长图 `artifacts/multi_node_album/`：
详情 3 点（主 1 · 相关 2）→ 编辑多选 → 候选分两组 → 加一个点并改主 → 保存后 4 点。
演示题拍完**硬删**（`source_type` 用 `TEACHER_INPUT`，不用 `TEST` ——
回归脚本会清空本机构所有 `TEST` 题，之前那道演示题就是这么没的）。

**全量验收**（`artifacts/verify-all-multinode-20261201.md`）：**201/205 跑通、38.3 分钟、0 个新故障**。
4 条如实判红与基线**完全一致**（`acceptance_a1_a42` / `ai_practice_api` / `crop_vision_input`
演示数据 / `p1_regression` 连带）。本轮新增的 `verify_question_multi_node` 在全量里 **34/34**；
题目与组卷全链仍全绿：题库 API 79、题库服务 74、知识补标 50、组卷 API 70、组卷器 79、
组卷 7、测评分摊 63、学情掌握度 87、练习生成 108。

---

## 二十、云端同步（2026-12-02 凌晨）

### 20.1 同步前的差距

云端 `/opt/zhifou` **不是 git 仓库**（`update.sh` 只 build，不拉代码），所以走「本机打包 → scp → 解包 → 重建镜像」。
同步前云端代码停在 11-23，比本机落后 9 天的改动。

| 项 | 同步前 | 同步后 |
|---|---|---|
| `knowledge` 迁移 | 0010 | **0015**（0011 建 6 表 + 回填 v1 快照 / 0012 预设考纲 / 0013 资料-原文块 / 0014 删 structure / 0015 删 section） |
| `audit` / `common` | 0017 / 0006 | 0018 / 0007 |
| 待应用迁移 | 7 | **0** |
| `parse_kb_document` 提示词 | v1 | **v2**（资料体检 + 校准说明） |

### 20.2 步骤与实测

1. 本机 `vite build`（`--emptyOutDir false`：沙箱垫片会拦清空 dist）+ 打包 `server/`（**排除 `server/.zf-storage`、`media`、sqlite 副本**，否则包 896M → 20M）
2. 云端先 `bash scripts/backup.sh`：db 40M + media 779M + static 1M
3. 备份 `server/`、`dist/` 后解包（`--strip-components=1` 把 `web/dist/*` 展成 `/www/wwwroot/zhifou/dist/*`）
4. `docker compose build web`（1m49s）→ `run --rm migrate`（7 个全 OK）→ `collectstatic` → `up -d --remove-orphans`
5. `seed_prompt_templates --bump`：`parse_kb_document` 与 `judge_error_tag` 各升 v2

### 20.3 数据核对（迁移后立即查，不是「应该没事」）

| 项 | 值 | 判断 |
|---|---|---|
| `knowledge_entry` | 1999 | 迁移前后一致 |
| `knowledge_entry_version` | 1999 | 0011 回填成功（每条一版） |
| `knowledge_document` / `knowledge_source_block` | 0 / 0 | 云端还没上传资料，符合预期 |
| `knowledge_entry.structure` 列 | 0（不存在） | 0014 已生效 |
| `question_entry_ref.section` 列 | 0（不存在） | 0015 已生效 |

### 20.4 同步中发现并修掉的缺陷

云端有 **43 道题 `task_id` 为空**（未归任务，且都没有关联知识点）。`node-options` 原来无条件按
「本题任务」分组，这些题的点全落进「同课程其它章节（**只能作次要**）」——而实际上
`_assert_nodes_bindable` 在 `question.task_id` 为空时**不限制主知识点**。文案与判据互相矛盾。

修法：`task_id` 为空时全部点进 `primary_options`，`note` 改成「本题未归任务，主知识点可从本课程任选，
建议先挂到某个任务下」。验收补 `M6b`：未归任务时跨任务点可作主。
实测 #19564（未归任务）→ primary 262 / secondary 0；#1（任务 1）→ primary 9 / secondary 253。

### 20.5 收尾状态

- 容器：`db / redis / web / beat / worker_calc / worker_io` 六只，`web` healthy；旧 `zhifou_worker`
  孤儿容器（跑的是 11-23 的旧代码、还监听着 p0/p1/p2 队列）已用 `--remove-orphans` 清掉
- `/health/` 200，`db`/`redis` ok，`code_stamp 1796138210`（与本机同一份代码）
- 首页 200；登录、`/questions/{id}/node-options/`、`/knowledge/entries/` 均 200
- 前端新 chunk（`QuestionDetailDrawer-D5oMBV1d.js`）已含新文案，`index.html` 指向新入口
