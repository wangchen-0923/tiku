---
trigger: model_decision
description: "在 D:/tiku（知否题库 / Django+Vue3 刷题批改系统）做任何开发、调试、数据库查询、迁移、接口联调、前端修改、截图验收、业务规则判断之前，先读本规则，按任务类型加载对应的项目记忆文件。本项目有大量沉淀约定，不读会重复踩坑。"
---

# 知否题库项目记忆索引

本项目长期沉淀的硬约束、业务口径和环境参数放在 `.workbuddy/memory/`。它们不是可选背景，而是过去反复踩坑后定稿的事实源。开始任何实质工作前，按下面的"任务类型 → 必读文件"加载。

## 任务类型 → 必读文件

| 任务 | 必读 |
|---|---|
| 任何改动前的环境准备、连库、起服务、端口排查 | @.workbuddy/memory/ENV.md |
| 类/班级/试卷/作业/配图/知识库的所有权与读写判据 | @.workbuddy/memory/RULES.md |
| 环境之外的已知陷阱、静默降级、ORM 字段坑 | @.workbuddy/memory/PITFALLS.md |
| 教材知识点同步、录入、AI 校对、配图分割等专题 | @.workbuddy/memory/TOPICS.md |
| 课程/教材现状与命令 | @.workbuddy/memory/COURSES.md |
| 全局索引与最新定稿口径 | @.workbuddy/memory/MEMORY.md |
| 具体某天的决策来龙去脉 | @.workbuddy/memory/（按日期 YYYY-MM-DD.md 定位） |

## 项目根规则

项目根 `AGENTS.md` 是 always_on 的硬约束（界面文案删减、三方体检、基线不复归零）。它已由 Antigravity 自动加载，此处不重复。技术方案全文在 `docs/tech/`，缺陷编号与统一指标口径见 `docs/tech/14-缺陷登记册与统一指标口径.md`。

## 三条最贵的教训（先记住，细节查 PITFALLS.md）

1. 静默降级最高频：`setdefault`、`?? 默认值`、`dict.get()` 判真假、参数名不匹配都不抛错。ORM 上用 `getattr(obj,"字段","")` 会因字段名写错而恒空串、接口仍 200。一律直接属性访问。
2. 活库数据不能进断言：要么结构性对账，要么在必定回滚的事务里自建；前提不具备就显式 skip 并写原因，不许 `check(True)` 顶替。
3. "跑绿过一次"不证明现在还绿：改动后跑 `scripts/run_verify_all.py` 全量复跑；造数与清理必须"自建 + 记 id + 可重复跑"。

## 交付前必做

每次开发完成后，必须用真实界面截图检验业务流程，不能只凭单元/接口脚本、类型检查、构建通过就宣布完成。细则见 `docs/tech/` 与 `AGENTS.md`。
