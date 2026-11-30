#!/usr/bin/env python
"""尺寸公差「上/下偏差」里 0 的对齐（GB/T 4458.5）

    python scripts/verify_math_tolerance.py

**规则（一句话）**：某一侧偏差是 `0` 时，这个 `0` 落在另一侧的**个位数**
（小数点前那一位）下面 —— 不是贴在 `+` 下（KaTeX 默认，两行共用左起点），
也不是对齐末位（上一版就是这么做的，见 V-126）。

判据分三层：
  A. 三处实现都在（前端 / PDF SSR / 后端降级），且**入口都接上了** ——
     「函数写了但没人调」是本仓库出过的错（见 AGENTS.md 2.3 路径可达）。
  B. 行为正确：同一组用例喂进前端与 PDF 两份实现，输出必须逐字相同；
     `0` 被顶到**个位**、普通上下标不被动、旧形态（补到末位）不得复现。
  C. 后端纯文本降级**必须把 phantom 内容整体丢掉**。
     `\phantom{+}` 一旦漏出去，Word 导出的题干会多一个 `+`，
     而 `\phantom{+0.02}` 会多一段 `+0.02` —— 后者看起来还挺像那么回事，
     没人会怀疑它。

★ 本脚本不连数据库、不需要跑服务：A/C 组是源码 + 纯函数，B 组用 node 直接
  加载前端 `.ts`（类型剥离）与 render-service 的 `.js`。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web" / "src" / "utils" / "math.ts"
SSR = ROOT / "render-service" / "src" / "math.js"
PY = ROOT / "server" / "apps" / "common" / "mathtext.py"

NODE_PY = Path(
    "C:/Users/Administrator/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"
)

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


# ══════════════════════════════════════════════════════════════
#  A · 三处实现都在，且入口接上了
# ══════════════════════════════════════════════════════════════
def part_present() -> None:
    web = WEB.read_text(encoding="utf-8")
    ssr = SSR.read_text(encoding="utf-8")
    py = PY.read_text(encoding="utf-8")

    check("A01 前端有 alignTolerance() 实现",
          "export function alignTolerance(" in web, "")
    check("A02 ★ 前端的 renderTex 真的调了它（不是写了个没人用的函数）",
          "katex.renderToString(alignTolerance(tex)" in web, "")
    # 定义 1 处 + 两个方向各调 1 次 = 3
    check("A03 前端有两个方向的分支（0 在下标 / 0 在上标）",
          web.count("isToleranceSide(") >= 3,
          f"出现 {web.count('isToleranceSide(')} 次（定义 1 + 调用 2）")

    check("A04 render-service 有同构实现",
          "export function alignTolerance(" in ssr, "")
    check("A05 ★ render-service 的 renderTex 也调了它（否则导出的 PDF 不对齐）",
          "katex.renderToString(alignTolerance(tex)" in ssr, "")

    check("A06 后端降级认识 phantom（否则 Word 里会多出 + 号）",
          '"phantom", "hphantom", "vphantom"' in py, "")
    check("A07 phantom 分支在 strip_tex 里（丢内容，不是丢命令名）",
          py.count('("phantom", "hphantom", "vphantom")') >= 2,
          f"出现 {py.count(chr(34) + 'phantom' + chr(34))} 处（strip_tex + 宽度估算）")
    # ★ 补偿宽度必须是「个位之前」，两处都用 intPart 去掉末位来算。
    #   上一版是 `u.slice(0, -1)`（整串去掉最后一个字符 = 右边缘对齐），
    #   这里正面钉住新算法，写回去就红。
    check("A08 ★ 前端按「个位之前」算补偿宽度（不是整串去掉末字符）",
          "intPart.slice(0, -1)" in web and "u.slice(0, -1)" not in web,
          "tolerancePad 用 intPart.slice(0, -1)")
    check("A09 ★ render-service 同构（同样按个位之前算）",
          "intPart.slice(0, -1)" in ssr and "u.slice(0, -1)" not in ssr, "")


# ══════════════════════════════════════════════════════════════
#  B · 前端 / PDF 两份实现行为逐字一致
# ══════════════════════════════════════════════════════════════
CASES = [
    # (输入, 期望输出, 说明)
    (r"\varphi 50^{+0.025}_{0}",
     r"\varphi 50^{+0.025}_{\phantom{+}0}",
     "0 在下标 → 顶到个位（小数点前那位）"),
    (r"\varphi 50^{0}_{-0.013}",
     r"\varphi 50^{\phantom{-}0}_{-0.013}",
     "0 在上标 → 顶到个位"),
    (r"\varphi 120^{+12.5}_{0}",
     r"\varphi 120^{+12.5}_{\phantom{+1}0}",
     "整数位有多位 → 补到个位之前，不是只补符号"),
    (r"\varphi 20^{0.5}_{0}",
     r"\varphi 20^{0.5}_{0}",
     "宽侧以个位开头 → 两行本来就共用左起点，不补"),
    (r"\varphi 20^{+.5}_{0}",
     r"\varphi 20^{+.5}_{0}",
     "没有整数位（+.5）→ 定位不到个位，保持原样"),
    (r"\varphi 50^{+0.025}_{-0.013}",
     r"\varphi 50^{+0.025}_{-0.013}", "两侧都有值 → 不动"),
    (r"x^{0}_{0}", r"x^{0}_{0}", "两侧都是 0 → 不动"),
    (r"x^{0}_{1}", r"x^{0}_{1}", "普通上下标 → 不动（居中才是对的）"),
    (r"a^{2}_{3}", r"a^{2}_{3}", "普通上下标 → 不动"),
    (r"\varphi 50^{+0.025}_0", r"\varphi 50^{+0.025}_0",
     "单字符下标（非 ^{}_{} 形态）→ 超出范围，保持原样"),
    (r"\frac{1}{2}", r"\frac{1}{2}", "分数 → 不碰"),
]

JS_RUNNER = """
const mod = await import(process.argv[1])
const cases = JSON.parse(process.argv[2])
const out = cases.map(([src]) => mod.alignTolerance(src))
console.log(JSON.stringify(out))
"""


def run_node(module_url: str) -> list[str]:
    proc = subprocess.run(
        ["node", "--experimental-strip-types", "--input-type=module", "-e",
         JS_RUNNER, module_url, json.dumps([[c[0]] for c in CASES])],
        capture_output=True, text=True, cwd=str(ROOT),
    )
    if proc.returncode != 0:
        print(proc.stderr[-800:])
        return []
    return json.loads(proc.stdout.strip().splitlines()[-1])


def part_behavior() -> None:
    web_out = run_node("file:///D:/tiku/web/src/utils/math.ts")
    ssr_out = run_node("file:///D:/tiku/render-service/src/math.js")

    if not web_out or not ssr_out:
        check("B01 能加载两份实现", False, "node 执行失败，见上方 stderr")
        return

    check("B01 两份实现存在且可调用", len(web_out) == len(CASES),
          f"前端返回 {len(web_out)} 条 / PDF 返回 {len(ssr_out)} 条")

    for i, ((src, want, desc), got_w, got_s) in enumerate(
            zip(CASES, web_out, ssr_out), start=2):
        check(f"B{i:02d} 前端 · {desc}", got_w == want, f"{got_w}")
        check(f"B{i:02d}b ★ PDF 与前端逐字一致 · {desc}", got_s == got_w, got_s)

    # ★ 回归闸门：上一版补的是「整串去掉末字符」（补到末位），落点对但位置错。
    #   这条专门挡「有人觉得右边缘齐了就行」再改回去。
    worst = web_out[0]
    check("B90 ★ 不再出现「补到末位」的旧形态 \\phantom{+0.02}",
          "\\phantom{+0.02}" not in worst, worst)
    check("B91 ★ 补偿宽度只到个位之前（+0.025 → +，不是 +0.02）",
          worst == r"\varphi 50^{+0.025}_{\phantom{+}0}", worst)


# ══════════════════════════════════════════════════════════════
#  C · 后端纯文本降级丢弃 phantom 内容
# ══════════════════════════════════════════════════════════════
def part_degrade() -> None:
    import os
    sys.path.insert(0, str(ROOT / "server"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

    from apps.common.mathtext import strip_tex, tex_width_em  # noqa: E402

    # ① 前端渲染时才会加 phantom，库里存的仍是原文 → 降级不该看到它
    # ★ 降级会把数字映射成上标 Unicode（`⁺⁰.⁰²⁵`），所以不能去找字面 "+0.025"
    plain = strip_tex(r"\varphi 50^{+0.025}_{0}")
    check("C01 库里的原文（无 phantom）降级成上标形态",
          "phantom" not in plain and "⁰" in plain and "₀" in plain, plain)

    # ② 有人手写了 phantom（或未来某处存了），必须整体丢弃
    with_phantom = strip_tex(r"\varphi 50^{+0.025}_{\phantom{+}0}")
    check("C02 ★ 带 phantom 的 tex 降级后不含 phantom 字样",
          "phantom" not in with_phantom, with_phantom)
    # ★★ 最硬的一条：phantom 对纯文本降级应当**完全无痕** ——
    #    带与不带，输出逐字相同。它只是给浏览器看的排版指令。
    check("C03 ★★ 带不带 phantom，降级结果逐字相同（phantom 在文本里无痕）",
          with_phantom == plain, f"带={with_phantom} / 不带={plain}")

    # ③ 旧形态（补到末位）也不能漏 —— 万一历史数据/别人的 TeX 里这么写
    legacy = strip_tex(r"\varphi 50^{+0.025}_{\phantom{+0.02}0}")
    check("C04 ★ 旧形态 \\phantom{+0.02} 同样无痕",
          legacy == plain and "0.02" not in legacy,
          f"降级={legacy}")

    # ④ 宽度估算：phantom 看得见宽度、看不见内容
    # ★ 不能在「上下标位置」上验 —— 那里宽度有 0.85em 的上限，算与不算都落在
    #   同一个数上，断言会变成永远成立的空判据（真踩到过）。
    w_bare = tex_width_em(r"ab")
    w_wide = tex_width_em(r"a\phantom{+0.025}b")
    check("C05 ★ 宽度估算把 phantom 内容计入（折行才不会偏）",
          w_wide - w_bare > 2.0, f"不带宽={w_bare:.2f}em 带宽={w_wide:.2f}em")
    w_raw = tex_width_em(r"\varphi 50^{+0.025}_{0}")
    w_ph = tex_width_em(r"\varphi 50^{+0.025}_{\phantom{+}0}")
    check("C06 上下标位置的宽度估算没把 phantom 算两遍",
          w_ph <= w_raw + 0.6, f"{w_ph:.2f} vs {w_raw:.2f}")


# ══════════════════════════════════════════════════════════════
#  D · 渲染入口的输出里真的带上了 phantom
# ══════════════════════════════════════════════════════════════
def part_entry() -> None:
    js = """
const mod = await import(process.argv[1])
const html = mod.renderTex('\\\\varphi 50^{+0.025}_{0}')
// 只取上下标那一段：正文里的 `0.025` 不能混进来干扰判定
const i = html.indexOf('msupsub')
const seg = i < 0 ? '' : html.slice(i)
const hidden = [...seg.matchAll(/style="color:transparent;"?>([^<]*)</g)].map((m) => m[1])
console.log(JSON.stringify({ hasTransparent: seg.includes('color:transparent'), hidden }))
"""
    proc = subprocess.run(
        ["node", "--experimental-strip-types", "--input-type=module", "-e",
         js, "file:///D:/tiku/web/src/utils/math.ts"],
        capture_output=True, text=True, cwd=str(ROOT),
    )
    if proc.returncode != 0:
        check("D01 renderTex 可调用", False, proc.stderr[-400:])
        return
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    check("D01 ★ renderTex 的输出里出现透明占位（说明真的走过去了对齐）",
          data["hasTransparent"], "")
    # ★ 占位内容只能是 `+`（个位之前那一段）。若里面出现 `0.02`，
    #   说明算法又退回「补到末位」了 —— 这正是 V-126 的形态。
    check("D02 ★ 占位内容只有个位之前那一段（`+`，不是 `+0.02`）",
          data["hidden"] == ["+"], json.dumps(data["hidden"], ensure_ascii=False))


def main() -> int:
    part_present()
    part_behavior()
    part_degrade()
    part_entry()

    bad = [r for r in results if not r[1]]
    print("-" * 60)
    print(f"PASS {len(results) - len(bad)} / FAIL {len(bad)}")
    if bad:
        print("\n失败项：")
        for name, _, detail in bad:
            print(f"  · {name}  {detail}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
