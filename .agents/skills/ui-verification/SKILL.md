---
name: ui-verification
description: "开发完成后的真实界面截图验收流程（D:/tiku 用户明令强制）。每当完成一个前端/交互/学情/批改相关功能并准备宣布完成前，必须执行本技能：起服务→造幂等演示数据→Edge 无头真实操作关键路径→逐步截图→目视质检→整理画廊。仅在准备收尾交付、或用户要求截图验证/演示验收时触发。"
---

# 界面截图验收（交付前强制）

用户明令：不能只凭单元/接口脚本、类型检查、构建通过就宣布完成。接口 200 不代表页面正确（曾出现掌握度明细未渲染但接口 200，靠截图抓出）。

## 执行顺序

1. **服务就绪**：确认 `start.py` 管理的后端 8001 / 前端 5173 在线。若 `start.py` 活着，不要自己再起 runserver 抢 8001。
2. **造演示数据**：用 `scripts/prepare_demo_flow.py` / `prepare_student_demo.py` 造一条可连续演示的数据，要求幂等、记 id、可复跑，不要按名字找既有实体再批量删。
3. **真实操作**：Edge 无头浏览器 `--remote-debugging-port=9222`，视口按端选择（教师端/学生端），复用 `capture_demo_screens.js` / `capture_student_screens.js`，真实走关键路径，逐步截图。
4. **目视质检**：用图片查看工具逐张看，空白/加载态/发白一律重拍。
5. **整理交付**：编号整理成 `index.html` 画廊 + 全流程长图（`build_*_screenshot_album.py`）。

## 发现问题

截图暴露的真实缺口当场修（例：结果弹层只渲染一句话，改成逐条 before→after/delta），修完类型检查后重拍，不留到下一次。

## 相关文件

- 环境端口账号：`.workbuddy/memory/ENV.md`
- 项目硬约束：`AGENTS.md`
- 收尾教训：`.workbuddy/memory/MEMORY.md` 三条最贵的教训
