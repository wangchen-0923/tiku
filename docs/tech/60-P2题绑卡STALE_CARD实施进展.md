# 60 · P2 题绑卡与版本锁实施进展

> 2026-12-20；从 `849d07e` 继续。**P2 只做了派生 STALE 提示，不是完整版。**

## 已完成：旧题引用过期卡派生 STALE_CARD

- 不新增冗余状态列：`QuestionEntryRef.is_current=True` 且
  `entry_version.version_no != entry.current_version_no` 即为过期引用。
- `GET /knowledge/questions/{qid}/entry-refs/` 在原字段上新增：
  `version_title`、`version_no`（锁定版本）、`current_version_no`（卡当前版本）、
  `is_stale`、`stale_code`（过期时 `STALE_CARD`，否则 null）。原 `title/version_no/source` 保持兼容。
- `GET /knowledge/reviews/?kind=stale` 返回 `kind=STALE_CARD` 清单：
  question_id / entry_id / version_title / ref_version_no / current_version_no / created_at；
  `counts.stale` 同步计数。**没有并入旧 kind=all**（旧审核页只认识 NEW/REWRITE），避免破坏旧入口。
- `QuestionDetailDrawer` 依据卡列表显示现有真实过期项：
  「待复核 · 卡已到 vN」；不改变绑定/解绑行为。
- 新增 `scripts/verify_card_ref_stale.py`：只读真库样本（当前 ref#4 指向 v1，卡已 v2）经 admin
  APIClient 验证 entry-refs 与 stale 队列；若未来该样本被处理，脚本会如实失败而不是假绿。
  当前 **PASS 8 / 0**；`verify_card_level.py` 20/0、`verify_p2_evidence.py` 43/0；水位线一致。
  `pnpm typecheck` + Vite build通过；本地服务重启 code_stamp=1797700293.734。

## 尚未做（P2 主债）

- **出处仍没锁版本**：6336条 `KnowledgeEntryVersion.source_spans` 仍空；普通 create/PATCH 不写快照；
  只有 rewrite accept 写 snapshot；`set_spans` 仍先删后建，旧 `QuestionEvidenceRef.span` SET_NULL 后
  只能读 live/slice fallback。不能把 STALE_CARD 派生提示当作「依据没漂移」。
- 没有真正创建 ref→改卡→自动 stale 的临时回归（目前验证真库现成的 v1/v2 样本）；也没有重绑 v2 后
  stale 清单消失/解绑消失的断言。
- 待复核只到 API kind=stale，**前端审核页还没有 STALE_CARD 列表/处理入口**；现在只有题详情徽标。
- 旧 `QuestionEntryRefsView` 仍仅用 can_read_question，POST/DELETE 无写权限；版本号不对时仍
  “取最新快照”兜底；`add_reference` 未校验 question/evidence 同机构与证据归属；证据 span 归属校验缺。
- 前端 pickableCards 仍只从题目的 cardScope 来，**不能跨任务/跨知识点搜全库 ACTIVE 卡**；
  `loadCardScope` 仍把 refs/scope 一起 catch 清空；只读态仍可能显示绑/解绑。
- `QuestionEvidenceRef` 无唯一约束，并发重复证据待收口；无审计日志。

P0/P1边界见 [57](57-P0批量执行与验证安全修复报告.md)、[59](59-P1块退场实施进展.md)。

## 后续增量（2026-12-20 01:17–01:20）：证据加载时冻结定位快照

为堵住「`set_spans` 先删旧 span → `QuestionEvidenceRef.span` SET_NULL → 旧题证据无法读原文」，
新增 `QuestionEvidenceRef.locator_snapshot` JSON（迁移 `knowledge.0023_evidence_locator_snapshot`，
仅加可空默认列，无存量回填）。模型 `evidence_locator.snapshot_locator()` 在证据写入时记录：
- span：原 span_id、document_id/title、start/end、heading_path、完整 normalized 原文切片、
  span_quote/verify_state；
- block 兜底：原 block_id、文本、seq/page/revision/offset/lifecycle等。
`EntryVersionService.add_reference`（当前唯一生产写证据路径）在 `update_or_create` 的 defaults
写入快照；`question_evidences` 与 `EvidenceService.trace` 有快照时优先读快照原文，绝不因 live
span 被换或 task 表删除而变化。旧 `locator_snapshot={}` 的2条现有证据仍按原 block 兜底读，不伪造历史。

`verify_p2_evidence.py` 在同一回滚事务新增4断言：写入即冻结 span 原文 → `set_spans` 替换后
旧 evidence.span_id 确实变 NULL → 依据区仍返回旧 span_id/旧区间/旧原文 → trace 也读旧快照
（`from_snapshot=true`）。总 PASS 43→**47 / 0**。同跑 `verify_card_level`20/0、
`verify_card_ref_stale`8/0、`verify_ai_generation`56/0、`verify_ai_explanation`19/0、
`verify_segment_quality_contract`18/0；水位线一致；`makemigrations --check`/`migrate --check`通过；
本地服务重启 code_stamp=1797700715.845。

★ 仍不是完整的「版本出处锁」：`KnowledgeEntryVersion.source_spans` 仍只有 rewrite accept 写入，
6336条旧版本快照仍空；普通 create/PATCH 不冻结版本级出处、set_spans 不升版本。当前只冻结
**已存在的逐条题目证据**，让它们不再随 live span 删除而失真；没有新证据写入的旧卡仍无锁。
生产也没有应用0023迁移（仍3e42903）。

## 版本级出处快照（2026-12-20 01:20–01:25）

补上上一节指出的「普通创建/编辑不写版本级出处」：

- `KnowledgeEntryService.snapshot_version()` 建版本时同时把当前 `source_spans`
  以 `evidence_locator.snapshot_locator()` 写进 `KnowledgeEntryVersion.source_spans`
  （含 span_id/document/start/end/heading_path/完整原文切片等）；普通 PATCH 后的新版本不再空。
- 新建卡 v1 起初先于 span 绑定创建；`_bind_entry_source_spans` 完成后调用
  `fill_unreferenced_current_version_spans`，只补**当前版本且尚无 QuestionEntryRef 引用**的 v1；
  重复 bind 刷新成最终 live spans；已被题引用的版本绝不被回写。
- `set_spans` 默认 **bump_version=True**：普通 `POST /entries/{id}/spans` 改出处时升一版，
  快照同时冻结新正文/新出处。`RewriteService.accept` 自己会建升版快照，改为
  `bump_version=False` 避免一次改出处升两版；`_span_snapshot` 也改用同一 `snapshot_locator`，
  以后 rewrite accept 的版本快照含完整原文而不只是 quote。

### 验证

- `verify_p2_evidence.py` **50 PASS / 0 FAIL**：
  - 新建卡绑定 span 后 v1.source_spans 被补全（span_id+完整原文）；
  - `set_spans` 替换出处令版本 N→N+1，新版本快照的 start/text 等于新段；
  - 替换后旧证据仍读 `locator_snapshot` 的旧原文（既有断言）。
- 同跑 `verify_card_level.py` 20/0（rewrite accept 仍只升一版且 v2 带出处）、
  `verify_knowledge_entry_crud.py` 101/0、`verify_p0_segment_scope_contract.py`37/0、
  `verify_segment_apply.py`19/0、`verify_segment_apply_logic.py`18/0、
  `verify_ai_generation.py`56/0、`verify_ai_explanation.py`19/0；水位线一致；
  `makemigrations --check`无变更；本地服务重启 code_stamp=1797701039.61。

### 边界

- **旧存量不能追认**：本地6336条旧版本的 source_spans 仍为空，2条旧证据 locator_snapshot
  仍为空；本次只保证此后新建/升版/写证据自带快照，没有把 live 内容伪造成历史快照。
- 仅以 `current_version_no` 判断 STALE 已能覆盖 set_spans 升版的新数据；但旧版本空快照时
  不能据此恢复历史出处，需要后续只读兼容/必要时人工核。
- P1 旧块写路径/接口/flag/prompt/归档、P2 审核页处理入口、全库搜卡、权限/并发校验仍未完成。

## 绑卡/解绑写权限收口（2026-12-20）

- `QuestionEntryRefsView` 原 `_question()` 只校验 `can_read_question`，任何能读公共题的教师
  都可能 POST/DELETE 改题的依据。现拆 `for_write=True`：POST/DELETE 统一调用
  `assert_content_writable(request.user, q, what="该题目")`（与题库改题同一权限事实源）；
  GET 仍只要求可读，不扩大读限制。公共库只读题现在被 403/409 拒绝，不会产生 ref。
- `verify_card_ref_stale.py` 增3断言（8→**11 PASS / 0 FAIL**）：动态找一道 admin 可读但不可写的
  APPROVED 公共题 → POST 绑卡被拒（403/409）→ 事务内期间 ref 行数不变→回滚零污染。
  `verify_card_level.py` 20/0；水位线一致。无新迁移。
- 尚未处理：取消“current_version_no 查不到时取最新版本”的静默兜底；绑定 DRAFT/ARCHIVED 卡；
  `add_reference` 的 question/version 同机构与证据 span/block 归属校验；证据唯一约束并发；
  跨任务/跨知识点搜索及只读态 UI 隐藏按钮；审核页 STALE 列表。

## 版本精确匹配与引用证据归属（2026-12-20）

- `QuestionEntryRefsView.POST` 不再在找不到 `version_no=current_version_no` 时静默取最新版本：
  无对应版本行返回 **409** 并提示先修版本；绑定只能锁卡声明的当前不可变版本。
- `EntryVersionService.add_reference()` 写入前增加约束：
  - question 必须存在且属于传入 org（不能用跨机构 id 写 QER）；
  - evidence.span 必须属于被引用的 entry 且同 org；
  - block-only 兜底时 block 必须通过 `KnowledgeEntryBlockRef` 真实挂在该 entry 上；
    不符合抛 `COMMON_VALIDATION_ERROR`，不会写出张冠李戴的证据。
- 原 `verify_card_level.py` 为造 STALE 只 `.update(current_version_no=3)` 不建 v3 行（依赖旧兜底，
  属测试假状态）；现改为调用 `snapshot_version` 真实升到 v3 并断言版本行存在。再增事务回滚断言：
  把 current_version_no 改为99（无v99快照）→ POST 绑卡 409 → 没有新建 current ref。
  该脚本 PASS 由20→**23/0**。
- `verify_p2_evidence.py` 50/0、`verify_card_ref_stale.py`11/0、
  `verify_ai_generation.py`56/0、`verify_ai_explanation.py`19/0、
  `verify_p0_segment_scope_contract.py`37/0；水位线一致；无模型变更/迁移。

剩余：错误证据未归属的显式负向用例尚未写；仍可绑定 DRAFT/ARCHIVED；证据唯一约束/并发、
跨点搜卡、只读态按钮、审核页 STALE 列表、旧块退场、生产未部署。

## 跨任务/跨知识点搜卡（2026-12-20）

- 新增 `KnowledgeEntrySelector.search_active_cards(org_id,user,q)`：
  同机构、ACTIVE、未软删、`visibility=ORG` 或本人 PERSONAL；标题或正文 `icontains q`。
  不依赖题目当前绑定的知识点范围，因此能找到别的任务/课程的 ACTIVE 卡。
- 新增 `GET /api/v1/knowledge/entries/search/?q=&limit=`（默认20，服务端硬夹1..50）：
  返回 `{q,total,items:[{id,title,entry_type,current_version_no,course_id,course_name}]}`；
  空 q 返回空，不泄露 DRAFT/其他教师 PERSONAL。
- 题详情「绑定卡」输入框改为全库搜索（250ms 防抖、序号丢弃过期响应），有结果总数/超限提示、
  搜索失败可重试；搜索结果显示版本和课程；原 cardScope 推荐仍保留（未输入时）。
- 新增 `scripts/verify_card_search.py`：真实 API 对 ACTIVE 卡标题搜到、同机构 ACTIVE验证、
  DRAFT 不出现、空 q空、limit≤50：**PASS 8/0**；`verify_card_level.py`23/0、
  `verify_card_ref_stale.py`11/0；水位线一致；`pnpm typecheck`+Vite build通过；
  本地服务重启 code_stamp=1797701788.981。
- 尚未做：跨校/个人可见性的大样本负向用例；审核页 STALE 列表；把 `loadCardScope` 失败按独立
  区域展示；只读态隐藏按钮；`add_reference` 归属校验的显式负向用例；遗留块、P0待决、生产部署。

## 审核页依据待复核列表（2026-12-20）

- 审核页筛选新增「依据待复核」（kind=stale）；`ReviewItem.kind` 扩为 `STALE_CARD`，
  队列计数新增 `stale`；stale 响应补齐 base/target_version_no 与 warnings 空数组，前端共用类型。
- 列表行显示「题 #N · 引 v旧 → 卡 v新」；点击该行跳到 `/questions?open=<question_id>` 处理，
  不进入采纳/驳回动作。`acceptCurrent` 对 STALE_CARD 明确禁止；旧 kind=all 仍未混入 stale。
- `verify_card_ref_stale.py` 11/0（核对 stale API 与旧 new 队列）、`verify_card_level.py` 23/0；
  水位线一致；`pnpm typecheck` + Vite build通过；本地服务重启 code_stamp=1797702100.626。
- 尚无自动化浏览器截图回归；题详情只读态、loadCardScope失败重试、审核页直接重绑/解绑处理仍未做。

## 证据唯一约束与 verified_at 语义（2026-12-20）

- `QuestionEvidenceRef.Meta.constraints` 新增两条部分唯一约束（迁移
  `knowledge.0024_evidence_ref_unique_locator`，已本地应用）：
  - `uq_qer_ref_span (question_ref,span) WHERE span IS NOT NULL`
  - `uq_qer_ref_block (question_ref,block) WHERE block IS NOT NULL`
  并发写同一题同一出处不再能堆重复证据；无定位行（两者NULL）不受限。
- `EntryVersionService.add_reference`：`verified_at` 仅对 `QUOTE_FOUND/QUOTE_NOT_FOUND`
  这类实际做过核对的写当前时间；`UNVERIFIED` 写 NULL，不再把“未验证”冒充已验证时间。
- `verify_p2_evidence.py` 新增事务内重复 span 证据断言：嵌套 atomic 捕获 IntegrityError，
  条数仍1。为满足新约束，原「both」夹具改为在已有 span 证据上补旧 block，
  另一个 block-only 证据用另一块，不再造重复行。PASS 50→**51/0**。
- 同跑 `verify_card_level`23/0、`verify_card_ref_stale`11/0、`verify_card_search`8/0、
  `verify_ai_generation`56/0、`verify_ai_explanation`19/0；水位线一致；
  `makemigrations --check`无变更；本地迁移0024已应用。
- 旧2条 QUOTE_FOUND block-only 证据 verified_at 本来为空，属历史数据，本轮不伪造补写。

## 仅 ACTIVE 卡可绑定（2026-12-20）

- `QuestionEntryRefsView.POST` 增加状态门禁：`entry.status != ACTIVE` → **409**
  「只有已发布的 ACTIVE 知识卡才能绑定为题目依据」；DRAFT/ARCHIVED 不再能被挂成依据。
- `verify_card_level.py` 原夹具用 DRAFT 卡直接绑卡（掩盖了这个口子）。现改为：
  先 POST 绑 DRAFT → 409 且无 current ref；再 `/publish/` 发布为 ACTIVE → 手工绑卡 200；
  其余 accept/STALE/解绑断言继续。通过数 23→**28/0**。
- `verify_card_ref_stale`11/0、`verify_card_search`8/0、`verify_p2_evidence`51/0；
  水位线一致；无模型变更/无新迁移。本地服务已重启。

## 外卡证据归属的显式负向回归（2026-12-20）

- `verify_p2_evidence.py` 新增：取另一张卡的真实 span，调用 `add_reference` 给本题；
  必须抛 `ZfError`（detail 含「不属于被引用的知识卡」），且事务内没有新增证据行。
  加上存在性检查共+3断言，PASS 51→**54 / 0**；无生产代码改动/无迁移。

## 题详情依据卡 UI 可恢复性（2026-12-20）

- `QuestionDetailDrawer` 依据卡读取异常不再静默清空后消失：新增 `cardError`，
  单独显示「依据卡加载失败：原因 + 重试」，重试仍走带序号的 `loadCardScope`（旧响应丢弃）；
  成功/下次加载开始时清空错误。属于错误+可操作自救信息，未加说明性文案。
- `readonly` 时不再渲染解绑按钮，也不渲染绑定入口（`cardPick`）；依据卡和版本/STALE
  状态仍可读。后端写权限仍是最终边界（上轮已加）。
- `pnpm typecheck`、Vite build通过；无后端模型/接口改动、无迁移。
- 未做自动化 UI 行为/截图回归（可访问只读样例和失败注入仍需真浏览器另验）；审核页
  STALE 行目前只跳题，不提供直接重绑/解绑。
