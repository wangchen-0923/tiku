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
