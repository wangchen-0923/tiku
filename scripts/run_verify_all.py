"""全量复跑 `verify_*.py` · U35 验收入口。

为什么需要它
------------
`verify_*` 有近百个，逐个手跑一次要半小时以上，于是很容易出现
「上次跑是绿的，改完没人再跑」——U30 逐个复跑时就炸出过**从写下那天
起一次没跑通过**的脚本（`verify_paper_scoring.py` 的 import 被插进了
括号里，整文件语法错误）。绿过一次不等于现在还是绿的。

规模（97 个脚本）决定了必须一次跑完并落一份证据，否则验收结论只能靠
「我记得跑过」。

关键约定
--------
★ **串行**：这些脚本都直接读写同一个开发库，并发跑会互相看见对方造的
  试卷/班级/学生，失败原因会变成「别人的中间状态」，无法定位。
★ **真库**：显式给出 `ZF_DB_ENGINE=postgres` 与端口。多数脚本内部
  `setdefault` 过 sqlite，不显式给就会连到空壳副本上、全绿但什么都没验
  （U30 修的就是这个；本脚本用 `setdefault` 之后**再断言**，见下）。
★ **失败不中断**：一个红项不该让后面 90 个不跑。全部跑完再汇总。
★ **不许改判据**：本脚本只统计退出码与脚本自报的通过数，
  不重算、不重试、不忽略。红了就是红了。

用法
----
    python scripts/run_verify_all.py                # 全部
    python scripts/run_verify_all.py --only paper,sheet   # 名字含关键字的
    python scripts/run_verify_all.py --skip h5,frontend   # 跳过需要浏览器的
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

PY = (
    r"C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime"
    r"\dependencies\python\python.exe"
)
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

#: 需要外部目标（部署后的服务器 / 隧道端口 / token 文件）才能跑的脚本。
#: 见 `_collect()` 里的说明 —— 本地跑它们只会得到「连不上」。
NEEDS_EXTERNAL = {"verify_batch_b_remote.py"}
CACHE = ROOT / ".cache"

# 脚本自报的汇总行，两种形态：
#   「通过 61 项，失败 0 项」 / 「✓ 全部通过」
RE_PASS = re.compile(r"通过\s*(\d+)\s*项[，,]\s*失败\s*(\d+)\s*项")
#: 验收报告式汇总：`PASS 14 / FAIL 9 / NODATA 19`。
#: ★ `NODATA` 不并进「失败」——它不是通过，但也不是「这几项红了」，
#:   单独在摘要里保留原样（见 `_parse` 的第三个返回值）。
RE_VERDICT = re.compile(
    r"PASS\s*(\d+)\s*/\s*FAIL\s*(\d+)(?:\s*/\s*NODATA\s*(\d+))?")
RE_ALL_OK = re.compile(r"全部通过")
#: 「脚本自己崩了」的痕迹。★ 业务裁定不会打堆栈（验收脚本都逐条 catch 并
#: 记 FAIL），崩溃一定会 —— 用它区分「如实判红」与「真故障」。
_CRASH = re.compile(
    r"Traceback \(most recent call last\)"
    r"|^RuntimeError: ",
    re.MULTILINE,
)


def _env() -> dict[str, str]:
    e = dict(os.environ)
    # ★ 显式给，不 setdefault：本脚本的意义就是「在真库上跑」。
    e["ZF_DB_ENGINE"] = "postgres"
    e["ZF_DB_HOST"] = "127.0.0.1"
    e["ZF_DB_PORT"] = "15433"
    e["ZF_DB_NAME"] = "zhifou"
    e["ZF_DB_USER"] = "zhifou"
    e["ZF_DB_PASSWORD"] = "zhifou"
    e["ZF_CACHE"] = "locmem"
    # ★★ 对象存储根必须显式给（2026-11-03）：`LocalStorage` 的默认值是
    #   `os.getcwd()/.zf-storage`，而本脚本从仓库根执行 → 落到
    #   `D:\tiku\.zf-storage`。开发库的源文件实际在 `server/.zf-storage`
    #   （2550 个文件；另一个根里只有 1262 个），于是
    #   `verify_ingest_structure_lines.py` / `verify_ingest_tables.py`
    #   报 `StorageError: 对象不存在` —— 那是**环境差异**，不是业务缺陷。
    #   逐个手跑时反过来（带了 ZF_STORAGE_ROOT 就绿、不带就红），
    #   正是「跑绿过一次不证明现在还是绿的」的一种变体。
    e["ZF_STORAGE_ROOT"] = str(ROOT / "server" / ".zf-storage")
    e["PYTHONPATH"] = r"D:\tiku\.devdeps;D:\tiku\server"
    e["PYTHONIOENCODING"] = "utf-8"
    # Windows 子进程的 text=True 默认按控制台代码页(GBK)解码，而 Node/Python
    # 校验脚本输出 UTF-8 → UnicodeDecodeError（2026-12-19 基线实测两处）。
    # 显式开 UTF-8 mode，让所有被调度的 Python 及其子进程用同一编码。
    e["PYTHONUTF8"] = "1"
    # ★ 全量的默认环境也必须是隔离机构：verify_ai_orchestrator 的 cleanup 会按
    #   org_id 清 AICallLog；如果继承到外部空值/0，它会退回复用「测试学校」，
    #   把真实调用台账当测试垃圾删掉。这里显式覆盖，不能 setdefault。
    e["ZF_VERIFY_ISOLATED_ORG"] = "1"
    e.pop("ZF_TASK_MODE", None)  # 用默认 inline，别让外部环境改变行为
    return e


def _collect(only: list[str], skip: list[str]) -> list[Path]:
    files = sorted(HERE.glob("verify_*.py"))
    # ★ 需要**外部目标**才成立的脚本默认不纳入（2026-11-23）：
    #   `verify_batch_b_remote.py` 打的是 `--base http://127.0.0.1:18080`
    #   （部署后经隧道转发的服务器实例），还要读容器内生成的 token 文件。
    #   本地直接跑必然 `URLError 10061`，红一次就把真正的红盖住了。
    #   要跑它请单独执行：
    #     python scripts/verify_batch_b_remote.py --base <url> --tokens <json>
    dropped = [f for f in files if f.name in NEEDS_EXTERNAL]
    if dropped:
        files = [f for f in files if f.name not in NEEDS_EXTERNAL]
        print("★ 跳过需要外部目标的脚本（单独跑）："
              + "、".join(f.name for f in dropped))
    if only:
        files = [f for f in files if any(k in f.name for k in only)]
    if skip:
        files = [f for f in files if not any(k in f.name for k in skip)]
    return files


def _parse(out: str, rc: int) -> tuple[str, int | None, int | None]:
    """返回 (摘要, 通过数, 失败数)。

    ★ `全部通过` 只在**退出码为 0** 时才采信：脚本正文里经常出现
      「A40 六条：全部通过」这种局部结论，按子串匹配会把失败的脚本
      标成「全部通过」——汇总表于是自相矛盾（状态列 FAIL、摘要列「全部通过」）。
    """
    hits = RE_PASS.findall(out)
    if hits:
        p, f = hits[-1]
        return f"通过 {p} / 失败 {f}", int(p), int(f)
    # ★ 验收报告式汇总（`PASS 14 / FAIL 9 / NODATA 19`）：
    #   原来只认「通过 X / 失败 Y」，于是这类脚本摘要列恒为「—」，
    #   读者只能看到状态而看不到「42 条里红了几条」。
    hits = RE_VERDICT.findall(out)
    if hits:
        p, f, nd = hits[-1]
        s = f"PASS {p} / FAIL {f}"
        if nd:
            s += f" / NODATA {nd}"
        return s, int(p), int(f)
    if rc == 0 and RE_ALL_OK.search(out):
        return "全部通过", None, None
    return "", None, None


#: 数据水位线要盯的表，以及「掉行数意味着什么」。
#:
#: ★★ 为什么需要（2026-12-03）：
#:
#:   某次验证跑完，班级 257 的 **1679 条 `ScoreResult` 全空**，
#:   而 209 个脚本**全部报得通**。原因是这些脚本对真实数据的破坏
#:   不在任何一条断言的覆盖范围内 —— 它们只断言「我造的那份数据对不对」。
#:
#:   真凶没锁死（每个脚本都用自建 org，grep 也找不到裸的整表 delete），
#:   最可能是某个脚本对**真实试卷**跑了组卷（`compose_by_rule` 会先清卷面题，
#:   `ScoreResult.paper_item` 是 CASCADE）。三道门已补：
#:     · `verify_paper_draft_lock.py` 锁定稿卷的结构
#:     · `seed_demo_scores.cleanup` 无清单不删
#:     · 本水位线
#:
#:   水位线不抓凶手，只保证**下一次一定被发现**：
#:   跑完全量，行数掉了就红，而不是等到截图发现一屏「未录成绩」。
#: `(模型名, app_label, 中文含义)` —— ★ 第二项是 **app_label**，
#: 不是模块路径：`apps.get_model("grading", "ScoreResult")`。
WATERLINE_MODELS = (
    ("ScoreResult", "grading", "学生评分"),
    ("PaperItem", "paper", "卷面题"),
    ("Response", "response", "作答"),
    ("Assignment", "assignment", "作业"),
    # ★ 派生表也盯（2026-12-03 补）：`KnowledgeMastery` 被脚本按 org 清空过
    #   931 行，而前四张表纹丝不动 —— 只盯源数据会漏掉「界面直接用的派生数据」。
    #   派生表允许被**重算**（行数可能变），但**掉到 0** 一定是被清了。
    ("KnowledgeMastery", "analytics", "掌握度"),
    # ★ 2026-12-19 补：当天 1251 条真实 P0 parse 台账在全量后被验证清空，
    #   而旧水位线只盯教学数据，完全没报警。台账/挂接/出处也不允许被测试删。
    ("AICallLog", "ai", "AI 调用台账"),
    ("KnowledgeEntryNode", "knowledge", "知识卡知识点挂接"),
    ("KnowledgeEntrySourceSpan", "knowledge", "知识卡原文出处"),
)


def _waterline(env: dict[str, str]) -> dict[str, int] | None:
    """取关键表行数快照。取不到就返回 `None`（不阻断跑全量）。

    ★ 用**独立子进程**取，不 import 到本进程：本脚本只是调度器，
      自己连库会把连接和子进程搅在一起（那些脚本都在同一个库上跑）。
    """
    code = (
        "import json, sys\n"
        "import django\n"
        "django.setup()\n"
        "from django.apps import apps\n"
        "out = {}\n"
        f"for name, app, _label in {WATERLINE_MODELS!r}:\n"
        "    out[name] = apps.get_model(app, name)._base_manager.count()\n"
        "print('WATERLINE=' + json.dumps(out))\n"
    )
    try:
        p = subprocess.run(
            [PY, "-c", code], cwd=str(HERE), env=env,
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60,
        )
    except Exception:  # noqa: BLE001
        return None
    for ln in (p.stdout or "").splitlines():
        if ln.startswith("WATERLINE="):
            import json as _json
            try:
                return _json.loads(ln[len("WATERLINE="):])
            except Exception:  # noqa: BLE001
                return None
    return None


def diff_waterline(
    before: dict[str, int] | None,
    after: dict[str, int] | None,
) -> list[tuple[str, str, int, int]]:
    """对比两次快照，返回**行数下降**的表：`[(label, name, before, after)]`。

    ★ 抽成纯函数是为了能被断言：告警逻辑本身如果没测过，
      「它会在该响的时候响」就只是推测。
      实测踩过的同类：`_watch` 的退步方向写反，用例没覆盖就一直静默。

    ★ 只报**下降**，不报上升：验证脚本自建数据后忘了清理会让行数上升，
      那是脏数据，不是数据丢失 —— 两者的处理方式完全不同。
    """
    if not before or not after:
        return []
    dropped: list[tuple[str, str, int, int]] = []
    for name, _app, label in WATERLINE_MODELS:
        b = before.get(name, 0)
        a = after.get(name, 0)
        if a < b:
            dropped.append((label, name, b, a))
    return dropped


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="只跑名字含这些关键字的（逗号分隔）")
    ap.add_argument("--skip", default="", help="跳过名字含这些关键字的（逗号分隔）")
    ap.add_argument("--timeout", type=int, default=600, help="单脚本上限秒")
    ap.add_argument("--out", default="", help="证据文件路径")
    a = ap.parse_args()

    only = [x for x in a.only.split(",") if x]
    skip = [x for x in a.skip.split(",") if x]
    files = _collect(only, skip)
    if not files:
        print("没有匹配的脚本")
        return 2

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_path = Path(a.out) if a.out else CACHE / f"verify-all-{ts}.md"
    CACHE.mkdir(exist_ok=True)

    env = _env()
    rows: list[dict] = []
    t_all = time.time()

    # ★ 数据水位线：跑前记一次，跑完再记一次。掉了就是**验证把真实数据删了**。
    wl_before = _waterline(env)

    print(f"共 {len(files)} 个脚本 · 真库 postgres:15433 · 逐个串行\n")
    for i, f in enumerate(files, 1):
        t0 = time.time()
        status = "OK"
        out = ""
        try:
            p = subprocess.run(
                [PY, str(f)], cwd=str(HERE), env=env,
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=a.timeout,
            )
            out = (p.stdout or "") + (p.stderr or "")
            if p.returncode != 0:
                status = "FAIL"
        except subprocess.TimeoutExpired as e:
            out = ((e.stdout or "") if isinstance(e.stdout, str) else "")
            status = f"TIMEOUT({a.timeout}s)"
        except Exception as e:  # noqa: BLE001
            out = f"{type(e).__name__}: {e}"
            status = "ERROR"

        elapsed = time.time() - t0
        rc = 0 if status == "OK" else 1
        summary, np_, nf = _parse(out, rc)
        if status == "OK" and nf:  # 自报有失败项 → 不算 OK
            status = "FAIL"
        # ★★ 2026-10-26 加：区分「**脚本跑通了，但验收项如实判红**」与
        #    「脚本自己崩了」。这两类在汇总里都是退出码 1，但含义完全相反：
        #      · 前者是**结论**（A31/A33/A34 业务未实现 → 就该红），
        #        修它要改产品，不是改脚本；
        #      · 后者是**故障**（Traceback / 超时），要马上修。
        #    判据用「输出里有没有 Traceback / 未捕获异常」——
        #    业务裁定不会打堆栈（验收脚本都逐条 catch），崩溃一定会。
        if status == "FAIL" and not _CRASH.search(out):
            status = "VERDICT"
        tail = ""
        if status != "OK":
            bad = [ln for ln in out.splitlines()
                   if "FAIL" in ln or "✗" in ln or "Traceback" in ln
                   or "Error" in ln]
            # ★ 2026-11-24：崩溃类（FAIL/TIMEOUT/ERROR）必须带上异常末行，
            #   否则证据里只有 "Traceback (most recent call last):" 一句，
            #   真正的异常类型和消息被 `[:240]` 砍掉 —— 故障无法定位，
            #   只能重跑才知道崩在哪，违背「落一份可定位的证据」的初衷。
            #   做法：关键字行 + 输出末尾的非空行（异常消息通常在最末）。
            if status in ("FAIL", "ERROR") or status.startswith("TIMEOUT"):
                tail_lines = [ln for ln in out.splitlines() if ln.strip()]
                for ln in reversed(tail_lines[-8:]):
                    if ln not in bad and not ln.startswith((" ", "\t")):
                        bad.append(ln)
                        break
            tail = " / ".join(dict.fromkeys(bad[-4:]))[:480]

        rows.append({"name": f.name, "status": status, "summary": summary,
                     "elapsed": elapsed, "tail": tail})
        mark = {"OK": "✓", "VERDICT": "△"}.get(status, "✗")
        print(f"[{i:>3}/{len(files)}] {mark} {f.name:<44} "
              f"{summary or status:<24} {elapsed:5.1f}s"
              + (f"\n         {tail}" if tail else ""))

    ok = [r for r in rows if r["status"] == "OK"]
    verdict = [r for r in rows if r["status"] == "VERDICT"]
    bad = [r for r in rows if r["status"] not in ("OK", "VERDICT")]
    total = time.time() - t_all

    # ★ 跑完再取一次水位线（放在汇总之前，证据文件要用）
    wl_after = _waterline(env)

    lines = [
        "# 全量验收复跑",
        "",
        f"- 时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        f"- 库：postgres 127.0.0.1:15433/zhifou",
        f"- 结果：**{len(ok)}/{len(rows)} 脚本跑通**"
        + (f"，**{len(verdict)} 个如实判红**（业务未实现，不是脚本故障）"
           if verdict else "")
        + (f"，**{len(bad)} 个真故障**" if bad else "")
        + f"，耗时 {total / 60:.1f} 分钟",
        "",
        "> 三态：`OK` 全绿 · `VERDICT` 脚本跑通但验收项如实判红（改产品，不是改脚本）"
        " · `FAIL/TIMEOUT/ERROR` 脚本自己崩了（马上修）",
        "",
        "| # | 脚本 | 结果 | 自报 | 用时 |",
        "|---|---|---|---|---|",
    ]
    for i, r in enumerate(rows, 1):
        cell = r["status"]
        if cell not in ("OK", "VERDICT"):
            cell = f"**{cell}**"
        lines.append(
            f"| {i} | `{r['name']}` | {cell} "
            f"| {r['summary'] or '—'} | {r['elapsed']:.0f}s |")
    # ★★ 数据水位线：掉行数必须在证据里留痕（不是只 print 一下）。
    #    209 个脚本全绿而 1679 条评分消失，就是「绿」这个信号不够用。
    dropped = diff_waterline(wl_before, wl_after)
    if wl_before and wl_after:
        lines += ["", "## 数据水位线", ""]
        if dropped:
            lines += [
                "**★ 跑完有表行数下降 —— 验证过程删掉了真实数据：**", "",
                "| 表 | 含义 | 跑前 | 跑后 | 少了 |",
                "|---|---|---|---|---|",
            ]
            for label, name, b, af in dropped:
                lines.append(f"| `{name}` | {label} | {b} | {af} | **{b - af}** |")
            lines += [
                "",
                "> 这些表不该被验证脚本改动。先查是哪条脚本动了真实数据，"
                "再用 `scripts/seed_demo_scores.py` 重建演示成绩。",
            ]
        else:
            parts = "、".join(
                f"{label} {wl_after.get(name, 0)}" for name, _m, label in WATERLINE_MODELS
            )
            lines.append(f"跑前跑后一致（{parts}）。")

    if verdict:
        lines += ["", "## 如实判红（业务未实现 / 数据不具备，**不是脚本故障**）", ""]
        for r in verdict:
            lines.append(f"- `{r['name']}` · {r['summary'] or '—'} · {r['tail'][:160]}")
    if bad:
        lines += ["", "## 真故障（脚本自己崩了）", ""]
        for r in bad:
            lines.append(f"- `{r['name']}` · {r['status']} · {r['tail'] or '无输出'}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print()
    print("=" * 72)
    print(f"{len(ok)}/{len(rows)} 脚本跑通 · 耗时 {total / 60:.1f} 分钟")
    if verdict:
        print(f"如实判红 {len(verdict)} 个（业务未实现，不是脚本故障）：")
        for r in verdict:
            print(f"  △ {r['name']} · {r['summary'] or '—'}")
    if bad:
        print("真故障：")
        for r in bad:
            print(f"  ✗ {r['name']} · {r['status']} · {r['tail'][:120]}")
    if wl_before and wl_after:
        dropped_main = diff_waterline(wl_before, wl_after)
        if dropped_main:
            print("\n★★ 数据水位线告警 —— 验证过程删掉了真实数据：")
            for label, _name, b, af in dropped_main:
                print(f"  {label} 少了 {b - af} 行（{b} → {af}）")
            print("  先查是哪条脚本动了真实数据，再用 seed_demo_scores 重建。")
        else:
            print("数据水位线：跑前跑后一致")
    print(f"证据：{out_path}")
    print("=" * 72)
    return 0 if not bad and not dropped else 1


if __name__ == "__main__":
    sys.exit(main())
