"""验收：导入告警的文案口径（U-INGEST-WARN）。

    <py3.12> scripts/verify_ingest_warning_copy.py

**纯文件检查，不连库**：这几条判据全部是「文本约定」，跑一次 0.1 秒，
可以放进任何提交前的检查里。

★★ 为什么需要它（2026-10-31 真机验收）：
   老师看到的是 `AI ANSWER_UNAVAILABLE: AI 未给出答案` —— 内部代码直接
   糊在脸上，而且前缀重复了一遍。修法不是「把那句话换个说法」，而是
   **把「产码」和「说人话」分开**：
     后端只产 `CODE: 诊断信息`  →  前端查 `ingestWarnings.ts` 出中文。
   于是这里要守住的也是这条边界：谁都不许偷偷把中文写回后端，
   谁也不许把一个没登记过的 code 裸着渲染出去。

判据：
  W01 后端 `_warn()` 的 code 位置全是 ASCII 大写码（不许写成中文句子）
  W02 后端产出的每个 code 都在前端映射表里（否则老师看到兜底文案）
  W03 映射表每条文案 ≤ 20 字（超了说明在写解释，该改布局）
  W04 映射表文案里不许出现 `_UNAVAILABLE` 这类 code 痕迹
  W05 `validationNotes()` 返回结构化对象，不是 `string[]`
  W06 模板里不许直接渲染 `warnings` 原始串
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AI_ASSIST = ROOT / "server" / "apps" / "ingest" / "ai_assist.py"
WARNINGS_TS = ROOT / "web" / "src" / "constants" / "ingestWarnings.ts"
IMPORT_VIEW = ROOT / "web" / "src" / "views" / "ImportView.vue"

FAILS: list[str] = []
PASSED = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


# ══════════════════════════════════════════════════════════════
#  解析
# ══════════════════════════════════════════════════════════════


def _read(p: Path) -> str:
    if not p.exists():
        print(f"找不到文件：{p}")
        sys.exit(2)
    return p.read_text(encoding="utf-8")


#: `_fail()` 动态拼出来的码：`AI_{dimension}_{UNAVAILABLE|BAD_PAYLOAD}`
_FAIL_DIMENSIONS = ("ANSWER", "NODE", "DIFFICULTY")


def backend_codes(src: str) -> tuple[set[str], list[str]]:
    """返回 (后端产出的 code 集合, 可疑的 _warn 实参原文)。

    ★ 不解析 AST：这里要的就是「字面量长什么样」，AST 反而看不出
      「有人把中文句子当 code 传进去」这件事。
    """
    codes: set[str] = set()
    bad: list[str] = []

    # 形式一：`_warn(item, "AI_XXX_YYY", "...")`
    for m in re.finditer(r'_warn\(\s*item\s*,\s*(f?)"([^"]*)"', src):
        is_f, lit = m.group(1), m.group(2)
        if re.fullmatch(r"[A-Z][A-Z0-9_]+", lit):
            codes.add(lit)
        elif not is_f:
            # 非 f-string 又不是纯大写码 → 有人往里写了中文/半截码
            bad.append(m.group(0))

    # 形式二：`_fail("ANSWER", res)` → 两个可能的码
    for m in re.finditer(r'_fail\(\s*"([A-Z]+)"', src):
        dim = m.group(1)
        if dim not in _FAIL_DIMENSIONS:
            bad.append(f"_fail 的维度不是 {_FAIL_DIMENSIONS}：{dim}")
            continue
        codes.add(f"AI_{dim}_UNAVAILABLE")
        codes.add(f"AI_{dim}_BAD_PAYLOAD")
    return codes, bad


def frontend_specs(src: str) -> list[tuple[str, str, str]]:
    """返回 [(code, text, tone)]，含精确表与前缀表。"""
    out: list[tuple[str, str, str]] = []
    for m in re.finditer(
        r"^\s{2}([A-Z][A-Z0-9_]+):\s*\{\s*text:\s*'([^']*)',\s*tone:\s*'(\w+)'\s*\},",
        src, re.M,
    ):
        out.append((m.group(1), m.group(2), m.group(3)))
    for m in re.finditer(
        r"\[\s*'([A-Z][A-Z0-9_]*)',\s*\{\s*text:\s*'([^']*)',\s*tone:\s*'(\w+)'\s*\}\]",
        src,
    ):
        out.append((m.group(1), m.group(2), m.group(3)))
    return out


def strip_vue_comments(src: str) -> str:
    """去掉 Vue 文件里的注释，只留会被**执行/渲染**的代码。

    ★★ 为什么必须做：W06 要判「模板里不许出现以 `w` 为根的插值」，而
      我们恰恰在模板上方写了一段解释「为什么不能写 `{{ w }}`」的注释。
      不剥注释，判据会把**自己的说明书**判红 —— 本轮这个坑在
      `listKpNodes(1)`、`不许用数组下标`、`QuestionOption.image_asset`
      三处各踩过一次。凡是「禁止出现某个字面量」的守则，都得先剥注释。
    """
    out = re.sub(r"<!--.*?-->", "", src, flags=re.S)      # HTML 注释
    out = re.sub(r"/\*.*?\*/", "", out, flags=re.S)       # 块注释 / 注释型 docblock
    # 行注释：只剥「整行以 // 开头」或「空白后 //」的，避开 `https://`
    out = re.sub(r"(?m)^\s*//.*$", "", out)
    out = re.sub(r"(?<![:'\"])//[^\n]*$", "", out, flags=re.M)
    return out


def frontend_prefixes(src: str) -> list[tuple[str, str, str]]:
    """只取 `INGEST_WARNING_PREFIXES` 那一段里的条目。

    ★ 单独解析而不是从 `frontend_specs()` 里筛：两处都是
      `['CODE', {text, tone}]` 的形状，混在一起就分不清
      「这个码是精确登记的还是靠前缀兜的」—— 而那决定了
      `parseWarning` 走哪条分支。
    """
    m = re.search(
        r"INGEST_WARNING_PREFIXES[^=]*=\s*\[(.*?)\n\]", src, re.S)
    if not m:
        return []
    body = m.group(1)
    return [
        (mm.group(1), mm.group(2), mm.group(3))
        for mm in re.finditer(
            r"\[\s*'([A-Z][A-Z0-9_]*)',\s*\{\s*text:\s*'([^']*)',"
            r"\s*tone:\s*'(\w+)'\s*\}\]",
            body,
        )
    ]


# ══════════════════════════════════════════════════════════════
#  用例
# ══════════════════════════════════════════════════════════════


def main() -> int:
    ai_src = _read(AI_ASSIST)
    ts_src = _read(WARNINGS_TS)
    view_src = _read(IMPORT_VIEW)

    codes, bad_warn = backend_codes(ai_src)
    specs = frontend_specs(ts_src)
    prefixes = frontend_prefixes(ts_src)
    spec_map = {code: (text, tone) for code, text, tone in specs}

    print("\n【W01 · 后端只产码，不产中文句子】")
    check("至少解析出 8 个 code（防止正则失效后空跑）", len(codes) >= 8,
          f"实际解析到 {sorted(codes)}")
    check("`_warn()` 第二参数全是 ASCII 大写码", not bad_warn,
          "\n        ".join(bad_warn))
    # ★ 反向断言：`_fail("ANSWER")` 必须真的在 `enrich_items` 里被用到，
    #   否则说明分级写了一半（产码但不报）
    check("ANSWER / NODE / DIFFICULTY 三档都有失败码",
          all(f"AI_{d}_UNAVAILABLE" in codes for d in _FAIL_DIMENSIONS),
          f"缺：{[d for d in _FAIL_DIMENSIONS if f'AI_{d}_UNAVAILABLE' not in codes]}")

    print("\n【W02 · 后端每个 code 前端都认识】")
    check("映射表解析到条目（防止正则失效后空跑）", len(spec_map) >= 10,
          f"实际 {len(spec_map)} 条")
    unknown = sorted(c for c in codes if c not in spec_map)
    check("没有「后端会产、前端查不到」的 code", not unknown,
          f"未登记：{unknown}")
    # 前缀表中的码不算漏登记，但精确码必须登记
    hidden = {"GROUP_CHILD", "GROUP_HEADER"}
    check("隐藏码只在隐藏集合里，不出现在映射表",
          not (hidden & set(spec_map)), f"重复：{hidden & set(spec_map)}")

    print("\n【W03 · 每条人话不超过 20 字】")
    too_long = [(c, t) for c, t, _ in specs if len(t) > 20]
    check("文案长度全部 ≤ 20 字", not too_long,
          "\n        ".join(f"{c}: {len(t)} 字 — {t}" for c, t in too_long))

    print("\n【W04 · 文案里不许出现 code 痕迹】")
    leaky = [(c, t) for c, t, _ in specs if re.search(r"[A-Z]{2,}_[A-Z_]+", t)]
    check("文案里没有 `_UNAVAILABLE` 这类大写码", not leaky,
          "\n        ".join(f"{c}: {t}" for c, t in leaky))

    print("\n【W05 · 校对页返回结构化提示】")
    check("`validationNotes` 返回 ParsedWarning 数组",
          bool(re.search(r"function validationNotes\([^)]*\)\s*:\s*ParsedWarning\[\]", view_src)),
          "仍是 string[]：语气只能靠文案猜，改一个字颜色就掉")
    check("用的是统一映射表，不是本地 switch",
          "parseWarnings(" in view_src and "@/constants/ingestWarnings" in view_src)

    print("\n【W06 · 模板不裸渲染原始告警】")
    # ★ 先剥注释：模板上方那段「为什么不能写 {{ w }}」的说明会被正则命中
    tpl_src = strip_vue_comments(view_src)
    bare = re.findall(r"\{\{\s*(?:it\.)?warnings[^}]*\}\}", tpl_src)
    check("没有 `{{ it.warnings }}` 这类直出", not bare, str(bare))
    # ★★ 这一条原来是 `\{\{\s*w\s*\}\}`，只有「一字不差地写 {{ w }}」才拦得住。
    #   而批次头当时写的是 `{{ w.length > 64 ? ... : w }}` ——
    #   从判据旁边走过去了，老师照样看到 `QUESTION_COUNT_MISMATCH` 小圆片。
    #   改成拦住**所有**以 `w` 为根的插值：只要原始串还进得了模板，就判红。
    #   ★ 正则必须「非贪婪吃到 `}}`」，不能用 `[^}]*` —— 旧写法
    #     `{{ w.length > 64 ? \`${w.slice(0, 64)}…\` : w }}` 里，模板字符串的
    #     反引号内有个 `}`，`[^}]*` 当场被截断，判据反而显示 OK。
    #     （本轮实测：换成正则前，同一段代码 W06 判 OK、W07 判 FAIL。）
    _interp = re.compile(r"\{\{(?:(?!\}\}).)*?\bw\b(?:(?!\}\}).)*?\}\}")
    raw_tpl = _interp.findall(tpl_src)
    check("模板里没有任何以原始串 `w` 为根的插值",
          not raw_tpl, str(raw_tpl[:3]))

    print("\n【W07 · 批次头也走同一张映射表】")
    check("批次告警先过 `parseWarnings` 再渲染",
          bool(re.search(
              r"const\s+batchNotes\s*=\s*computed[^\n]*\n?[^\n]*parseWarnings\(",
              view_src)),
          "批次头没走映射表 → 老师看到的是裸 code")
    # ★ D2 之后批次头按 code 归并计数，循环变量从 `batchNotes` 换成了
    #   `groupedBatchNotes`。判据跟着换变量名，但**没有放宽**：
    #   仍然要求渲染 `.text`；并且下面补了一条更严的 —— 归并分组必须
    #   **从 `batchNotes` 派生**，否则「绕开映射表自己拼一组 code」会溜过去。
    check("批次头渲染的是 `.text` 不是原串",
          bool(re.search(
              r"v-for=\"\(\s*n\s*,[^)]*\)\s*in\s+"
              # ★ 两种都是 camelCase 变量：`batchNotes` / `groupedBatchNotes`，
              #   后者的大写 B 不能写成小写（正则不分大小写就成摆设了）。
              r"(?:grouped)?[bB]atchNotes\b", view_src))
          and "{{ n.text }}" in view_src,
          "模板里找不到 `v-for=... in (grouped)batchNotes` + `{{ n.text }}`")
    check("归并分组源自 `batchNotes`（不绕过映射表自己拼 code）",
          bool(re.search(
              r"const\s+groupedBatchNotes\s*=\s*computed[^\n]*\n?[^\n]*"
              r"groupWarnings\(\s*batchNotes\.value\s*\)",
              view_src)),
          "`groupedBatchNotes` 不是从 `batchNotes` 派生 → 可能直接渲染裸 code")
    # 后端 `quality.BATCH_LEVEL_PREFIXES` 里的四个 + 页级的 `ZERO_QUESTIONS_ON_PAGE_n`
    # 都会出现在**批次**这一层。漏登记不报错，只是又变回裸 code。
    prefix_names = [p for p, _, _ in prefixes]
    for code in ("QUESTION_COUNT_MISMATCH", "NO_ITEMS", "SEGMENT_UNCERTAIN",
                 "PAGE_COUNT_MISMATCH"):
        check(f"批次级码 `{code}` 已登记",
              code in spec_map or any(code.startswith(p) for p in prefix_names),
              "不在映射表也不在前缀表")
    check("`ZERO_QUESTIONS_ON_PAGE_n` 走前缀匹配",
          "ZERO_QUESTIONS_ON_PAGE" in prefix_names,
          f"现有前缀：{prefix_names}")

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：" + "；".join(FAILS))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
