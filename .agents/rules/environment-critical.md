---
trigger: always_on
description: "知否题库项目的运行环境硬约束：解释器、环境变量、端口、账号。连库前必须核对 host:port/name。"
---

# 环境硬约束（D:/tiku）

连任何数据库前，先用脚本打印 `host:port/name` 核对。漏 `ZF_DB_PORT` 会静默连到 5432（另一项目同名库同密码），能查能写、一字不报。

- Python：`C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`
- `PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server"`（全 cp312，换 3.13/3.14 会 all 缺）
- `DJANGO_SETTINGS_MODULE=zhifou.settings.local`（脚本另需 `sys.path.insert` 两个目录）
- PostgreSQL：`127.0.0.1:15433/zhifou/zhifou`，Redis `16380`，`ZF_CACHE=locmem`
- 后端 `127.0.0.1:8001 --noreload`（不是 3000），前端 `5173`（不是 8080）
- 账号：`sysadmin/zf@sysadmin2026`（PLATFORM_ADMIN，org 空）；`admin/zhifou@2026`（ORG_ADMIN，org=1）

另两条高频坑：
- `start.py` 活着时不要自己起 runserver 抢 8001。
- "重启没生效"比 bug 更常见：改后端后用 `start.py --check-only` / `/health/` 的 `code_stamp` 确认；traceback 行号与磁盘源码对不上就是旧字节码。
- 跑迁移后必须重启，否则老接口整片 500；新列一律带 `db_default`。

完整排障见 `.workbuddy/memory/ENV.md`。
