"""公式语法闸门（P0）：**这段文本里的 TeX 写坏了没有**。

## 为什么需要这一层

`render-service/src/math.js` 一直是 `throwOnError:false, strict:'ignore'`
—— 写错的 TeX 会渲染成红字，但**没有任何一处机器检查**。于是：

    `\\varphi 80^{+0.025}_{-0.013}`  →  `\\varphi $80^{+0.025}_{-0.013}$`

φ 被留在 `$` 外面、数字进了公式，接口 200、库照样存进去、导出时
印成一串「\\varphi」字母。**错得很安静，正是本项目最贵的那类缺陷。**

## 为什么不用 KaTeX 试渲

`render-service` 要 Docker 起。开发机、CI、离线环境经常不在。
「服务在就校验、不在就跳过」看起来聪明，实际等于**闸门有一半时间是开的**
—— 而「以为拦住了」比「没拦」更危险。

我们的 TeX 子集极小（`formula.to_tex()` 只会拼 `\\varphi` / `\\mathrm` /
`^{}` / `_{}` / `\\pm` 这几个），所以用严格子集校验器比调渲染器更准：
它能给出**具体位置**，且永远能跑。

## 判据（全部硬错，不是风格建议）

| 码 | 抓什么 |
| --- | --- |
| `TEX_UNBALANCED_DOLLAR` | `$` 个数为奇数 |
| `TEX_UNBALANCED_BRACE`  | 公式段内 `{}` 不配对 |
| `TEX_DANGLING_SCRIPT`   | `^` / `_` 后面没有参数 |
| `TEX_BARE_COMMAND`      | **公式段外**出现数学控制序列（φ 漂在外面） |
| `TEX_UNKNOWN_COMMAND`   | 控制序列不在白名单（多半是拼错，KaTeX 会红字） |
| `TEX_EMPTY_MATH`        | `$$` / `$ $` 空公式段 |
| `TEX_EMPTY_ARG`         | `\\mathrm{}` / `\\text{}` 空参 |

★ 只做**硬错**。「公式里有中文」「该用 `\\mathrm` 却用了 `\\text`」这类
  风格问题不在此列 —— 它们渲染得出来，报进来只会让老师关掉提示。
"""

from __future__ import annotations

import re

#: 我们与模型都可能产出的控制序列。**不在表里就判红**，因为 KaTeX 同样
#: 认不出它（`throwOnError:false` 下渲染成红字，等于已经坏了）。
KNOWN_COMMANDS: frozenset[str] = frozenset({
    # 希腊字母（机械/电工卷里 φ 用得最多）
    "varphi", "phi", "Phi", "alpha", "beta", "gamma", "Gamma", "delta",
    "Delta", "theta", "lambda", "mu", "pi", "rho", "sigma", "tau",
    "omega", "Omega", "epsilon", "varepsilon", "eta", "xi", "psi",
    # 运算与关系
    "pm", "mp", "times", "div", "cdot", "ast", "star", "le", "leq",
    "ge", "geq", "ne", "neq", "approx", "equiv", "sim", "propto",
    "infty", "angle", "perp", "parallel", "circ", "prime", "degree",
    "triangle", "odot", "bullet", "because", "therefore",
    # 结构
    "frac", "dfrac", "tfrac", "sqrt", "overline", "underline",
    "overset", "underset", "left", "right", "middle", "big", "Big",
    "bigg", "Bigg", "mathbf", "mathrm", "mathit", "mathsf", "mathtt",
    "mathcal", "mathbb", "text", "textnormal", "operatorname",
    "sum", "prod", "int", "iint", "lim", "log", "ln", "lg", "sin",
    "cos", "tan", "cot", "sec", "csc", "max", "min", "exp",
    "begin", "end", "matrix", "pmatrix", "bmatrix", "vmatrix", "cases",
    "array", "vec", "hat", "bar", "dot", "ddot", "tilde", "widehat",
    "widetilde", "ldots", "cdots", "vdots", "ddots", "dots", "quad",
    "qquad", "space", "hspace", "textstyle", "displaystyle",
})

#: 单字符控制序列（`\\,` `\\;` `\\ ` `\\%` `\\{` `\\\\` …）也是合法的。
_SINGLE_CHAR_COMMANDS = frozenset(",;:! %&_#${}\\")

#: 匹配一个控制序列：`\\alpha` 或 `\\,`。`\\\\` 会被当成「两个反斜杠」，
#: 由 `_scan_commands` 单独处理（换行命令）。
_CMD_RE = re.compile(r"\\([A-Za-z]+|.)", re.S)

#: 公式段外**一旦出现就该报**的序列。取白名单里「只会出现在公式里」的那批：
#: 普通题干不会无端写 `\\varphi`，出现即说明被拆坏了。
_BARE_RE = re.compile(
    r"\\(?:varphi|phi|Phi|mathrm|text|mathbf|mathit|frac|dfrac|sqrt|"
    r"pm|mp|times|div|cdot|le|leq|ge|geq|ne|neq|approx|infty|"
    r"circ|degree|overline|underline|vec|hat|bar|sum|prod|int)(?![A-Za-z])"
)

#: `^` / `_` 之后允许出现的参数形态：`{…}` 或单个非空白字符。
_SCRIPT_RE = re.compile(r"[\^_]")


def _segments(text: str) -> list[tuple[bool, str, int]]:
    """切 `[(是否公式段, 片段, 起始下标)]`。`\\$` 是字面美元，不分段。

    ★ 不复用 `formula._split_math`：那个只服务 `to_tex()` 的替换流程，
      遇到不配对的 `$` 会**默认把剩余部分当普通文本**（不报错）——
      而这里恰恰要把「不配对」本身变成一个判据。
    """
    out: list[tuple[bool, str, int]] = []
    buf: list[str] = []
    start = 0
    i = 0
    n = len(text)
    in_math = False
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] == "$":
            buf.append("\\$")
            i += 2
            continue
        if ch == "$":
            # `$$` 视为一个 display 分隔符整体
            width = 2 if text.startswith("$$", i) else 1
            out.append((in_math, "".join(buf), start))
            buf = []
            in_math = not in_math
            i += width
            start = i
            continue
        buf.append(ch)
        i += 1
    out.append((in_math, "".join(buf), start))
    return out


def _brace_ok(body: str) -> tuple[bool, int]:
    """公式段内 `{}` 是否配对。返回 `(ok, 出错位置)`；`\\{` `\\}` 不算。

    ★ `\\` 必须先吃掉两个字符再判 —— 否则 `\\{` 里的 `{` 会被当成左括号，
      于是 `\\{x\\}` 被判「多了个闭括号」，一个正确的公式被判红。
    """
    depth = 0
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            i += 2          # 跳过 `\\{` / `\\}` / `\\\\` / `\\alpha` 的反斜杠
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False, i
        i += 1
    return depth == 0, (len(body) if depth > 0 else 0)


def _dangling_script(body: str) -> int:
    """`^` / `_` 后面有没有参数。返回首个出问题的位置，没有则 `-1`。

    ★ 合法的参数形态有两种：`{…}` 和**单个字符**（`x_1`、`30^\\circ`）。
      第一版把 `{` 也列进了「非法下一字符」，于是
      `\\varphi 50^{+0.025}_{-0.013}` 这种**完全正确**的公式被判红 ——
      闸门误报比漏报更糟：老师会直接关掉提示，然后真的错也看不见了。
      只有 `}` / `^` / `_` / `&` / 段尾 / 空白才是「后面没东西」。
    """
    for m in _SCRIPT_RE.finditer(body):
        i = m.end()
        if i >= len(body):
            return m.start()
        nxt = body[i]
        if nxt in "}^_&":
            return m.start()
        if nxt.isspace():
            # `x^ {2}`：中间隔空格。KaTeX 能认，但这是排版失误的常见来源，
            # 且我们的产物从不这么写 —— 只报不猜。
            return m.start()
        if nxt == "{":
            # `^{}` 空参数：`{}` 配对检查抓不到（它确实配对），但渲出来是空的。
            j = i + 1
            while j < len(body) and body[j].isspace():
                j += 1
            if j < len(body) and body[j] == "}":
                return m.start()
    return -1


def _unknown_command(body: str) -> tuple[str, int] | None:
    """公式段内首个白名单外的控制序列。返回 `(命令, 位置)`。"""
    for m in _CMD_RE.finditer(body):
        name = m.group(1)
        if name in KNOWN_COMMANDS or name in _SINGLE_CHAR_COMMANDS:
            continue
        return m.group(0), m.start()
    return None


def check(text: str) -> list[dict[str, str]]:
    """检查一段文本的公式语法。返回问题列表，空列表 = 通过。

    每条为 `{"code": 判据码, "detail": 人能看懂的一句话}`。
    """
    if not text or "$" not in text:
        # 没有公式分隔符的纯文本：唯一可能出问题的是「裸控制序列」
        m = _BARE_RE.search(text or "")
        if m:
            return [{
                "code": "TEX_BARE_COMMAND",
                "detail": f"公式外出现 {m.group(0)!r}（φ/公式命令漂在 $ 外面，"
                          f"导出会印成字面反斜杠）",
            }]
        return []

    issues: list[dict[str, str]] = []
    segs = _segments(text)

    # G01 美元符号配对：最后一段仍在公式里 → 前面有落单的 `$`
    if segs and segs[-1][0]:
        tail = segs[-1][1].strip()
        issues.append({
            "code": "TEX_UNBALANCED_DOLLAR",
            "detail": f"`$` 个数为奇数，末尾这段公式没有闭合：{tail[:30]!r}",
        })

    for is_math, body, _pos in segs:
        if not is_math:
            m = _BARE_RE.search(body)
            if m:
                issues.append({
                    "code": "TEX_BARE_COMMAND",
                    "detail": f"公式外出现 {m.group(0)!r}"
                              f"（φ/公式命令漂在 $ 外面，导出会印成字面反斜杠）",
                })
            continue

        # G06 空公式段
        if not body.strip():
            issues.append({
                "code": "TEX_EMPTY_MATH",
                "detail": "空的公式段（`$$` 或 `$ $`）",
            })
            continue

        # G02 大括号配对
        ok, at = _brace_ok(body)
        if not ok:
            issues.append({
                "code": "TEX_UNBALANCED_BRACE",
                "detail": f"公式段内 `{{}}` 不配对（位置 {at}）：{body[:40]!r}",
            })

        # G03 上下标悬空
        at = _dangling_script(body)
        if at >= 0:
            issues.append({
                "code": "TEX_DANGLING_SCRIPT",
                "detail": f"`^`/`_` 后面没有参数（位置 {at}）：{body[:40]!r}",
            })

        # G05 未知控制序列
        bad = _unknown_command(body)
        if bad is not None:
            name, _at2 = bad
            issues.append({
                "code": "TEX_UNKNOWN_COMMAND",
                "detail": f"未知的公式命令 {name!r}（KaTeX 会渲染成红字）",
            })

        # G07 空参数
        for m in re.finditer(r"\\(mathrm|text|mathbf|mathit|mathsf)\s*\{\s*\}", body):
            issues.append({
                "code": "TEX_EMPTY_ARG",
                "detail": f"`\\{m.group(1)}{{}}` 参数为空",
            })

    return issues


def is_valid(text: str) -> bool:
    """语法是否干净。供只需要布尔值的调用点用。"""
    return not check(text)


def first_code(text: str) -> str:
    """首个判据码，没有则空串。落库/告警时记一个短码比记整句更好检索。"""
    items = check(text)
    return items[0]["code"] if items else ""
