"""知识体系包 · 入库前格式校验。

对着 `docs/教材/《零件测量》知识点提取提示词.md` 那 21 条硬规则逐条判。
AI 吐出来的 JSON 先在**不碰数据库**的前提下过一遍，避免「导入失败但说不出哪错」。

★★ 三态口径（与 `scripts/run_verify_all.py` 一致）：

    PASS  该项合格
    WARN  能入库，但产出的知识点质量或观感会打折（可用 --strict 升级为 FAIL）
    FAIL  入库会失败，或入了库就是脏数据

★ 为什么必须 FAIL 而不是靠人看：
  · 编码不连续 / 重复  → `uq_knowledge_node_org_code` 撞键，整事务回滚
  · 知识点名跨任务重复 → 撞 `uq_task_knowledge_primary`，整事务回滚
    （加载器对每个 task 都写 `is_primary=True`，同名节点第二条必炸）
  · entries 不是字符串数组 → 加载器 `for content in entries` 会把字典当正文写进库

用法::

    python scripts/check_knowledge_pack.py <pack.json>
    python scripts/check_knowledge_pack.py <pack.json> --course-code LJCL --strict
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

#: 与 `apps/org/models.py: CODE_VALIDATOR` 同一条正则（1–80 位）
CODE_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff._-]{0,79}$")

#: `GradeBand` / `MajorLevel` 的合法取值（真源是 `apps/common/constants.py`）
GRADE_BANDS = {
    "PRIMARY", "JUNIOR", "SENIOR",
    "SECONDARY_VOCATIONAL", "HIGHER_VOCATIONAL",
}
LEVELS = {"SECONDARY", "HIGHER"}

#: 硬上限（`knowledge_node.name` = 200，但 `NodeCreateSerializer` 是 100；
#: 走 API 时 100 才是真实上限，这里取严）
NAME_HARD = 100
#: 风格上限（超出说明粒度太粗或名字是半句话）
CHAPTER_NAME_SOFT = 30
TASK_NAME_SOFT = 30
NODE_NAME_SOFT = 20

#: 允许的顶层键。多出来的键**不报错**（加载器只读固定键），
#: 但列出来提醒：别把 `issues` 当成入库数据。
TOP_KEYS_REQUIRED = ("meta", "course", "chapters")
TOP_KEYS_OPTIONAL = ("parts", "issues")

#: entries 里的「依赖上下文」表述。这些句子脱离教材就看不懂。
CONTEXT_PAT = re.compile(
    r"如图|见图|上图|下图|下表|如下表|见第\s*\d+\s*页|本节|上文|下文|"
    r"同学们|我们|注：|※|★"
)

#: 版式痕迹：Markdown 标题 / 项目符号 / 圆形序号
DECOR_PAT = re.compile(r"^(#{1,6}\s|\*\*|[-*+]\s|[•·]\s?|[①-⑳])")

#: 阿拉伯序号。「1. 读主尺」在步骤语境里合法，所以只 WARN。
NUM_PREFIX_PAT = re.compile(r"^\s*\d+\s*[.、)）]\s+")

#: 「思考与练习」类非正文标题。出现在任务名里说明把习题当任务了。
NON_CONTENT_PAT = re.compile(r"思考与练习|练习册|习题答案|编写说明|前言|目录|参考文献|索引")


class Report:
    """三态结果收集器。"""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []   # (code, state, detail)

    def add(self, code: str, ok: bool | None, detail: str) -> None:
        """`ok=None` 表示 WARN。"""
        state = "WARN" if ok is None else ("PASS" if ok else "FAIL")
        self.rows.append((code, state, detail))

    def count(self, state: str) -> int:
        return sum(1 for _, s, _ in self.rows if s == state)

    def dump(self) -> None:
        width = max(len(c) for c, _, _ in self.rows) + 2
        for code, state, detail in self.rows:
            mark = {"PASS": "PASS", "WARN": "WARN", "FAIL": "FAIL"}[state]
            print(f"  [{mark}] {code:<{width}} {detail}")
        print()
        print(f"  合计 {len(self.rows)} 项："
              f"PASS {self.count('PASS')} / "
              f"WARN {self.count('WARN')} / "
              f"FAIL {self.count('FAIL')}")


def _seqs_continuous(values: list[int]) -> tuple[bool, str]:
    """判「从 1 连续、无重复」。返回 (是否合格, 说明)。"""
    if not values:
        return False, "空列表"
    dup = sorted({v for v in values if values.count(v) > 1})
    if dup:
        return False, f"重号 {dup}"
    expect = list(range(1, len(values) + 1))
    if sorted(values) != expect:
        got = sorted(values)
        return False, f"应为 1..{len(values)}，实际 {got}"
    return True, f"1..{len(values)}"


def main() -> int:
    ap = argparse.ArgumentParser(description="知识体系包入库前校验")
    ap.add_argument("pack", help="知识体系包 JSON 路径")
    ap.add_argument("--course-code", default="LJCL",
                    help="期望的课程编码前缀（默认 LJCL）")
    ap.add_argument("--strict", action="store_true",
                    help="把 WARN 也算失败（CI 用）")
    args = ap.parse_args()

    path = Path(args.pack)
    if not path.exists():
        print(f"文件不存在：{path}")
        return 2

    # ── K-01 能不能解析 ──────────────────────────────
    try:
        raw = path.read_text(encoding="utf-8-sig")
        pack = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"【K-01】FAIL  JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}")
        print("        常见原因：尾逗号、单引号、注释、中文引号、代码围栏没删干净")
        return 1
    except UnicodeDecodeError as exc:
        print(f"【K-01】FAIL  不是 UTF-8 文本：{exc}")
        return 1

    rep = Report()

    if not isinstance(pack, dict):
        print(f"【K-01】FAIL  顶层不是对象，而是 {type(pack).__name__}")
        return 1
    rep.add("K-01", True, f"JSON 可解析，顶层为对象，{len(raw)} 字节")

    # ── K-02 顶层键 ─────────────────────────────────
    missing = [k for k in TOP_KEYS_REQUIRED if k not in pack]
    if missing:
        rep.add("K-02", False, f"缺顶层键：{missing}")
        rep.dump()
        return 1
    extra = [k for k in pack if k not in TOP_KEYS_REQUIRED + TOP_KEYS_OPTIONAL]
    rep.add("K-02", True,
            f"必需键齐备；可选键 {[k for k in TOP_KEYS_OPTIONAL if k in pack]}"
            + (f"；未识别键 {extra}（不影响入库，仅提示）" if extra else ""))

    course = pack["course"]
    chapters = pack["chapters"]
    parts = pack.get("parts") or []

    # ── K-03 课程编码 ───────────────────────────────
    cc = str(course.get("code") or "").strip()
    if not cc:
        rep.add("K-03", False, "course.code 为空：它是全部知识点编码的前缀")
    elif not CODE_RE.match(cc):
        rep.add("K-03", False, f"course.code={cc!r} 不符合编码正则（字母/数字/中文/._-，1–80 位，不能以 . 或 - 开头）")
    elif cc != args.course_code:
        rep.add("K-03", False, f"course.code={cc!r} 与期望前缀 {args.course_code!r} 不一致"
                               f"（编码前缀错了整棵树都要重编）")
    else:
        rep.add("K-03", True, f"course.code={cc}")

    # ── K-04 学段 / 层次枚举 ─────────────────────────
    gb = str(course.get("grade_band") or "")
    lv = str(course.get("level") or "")
    bad = []
    if gb not in GRADE_BANDS:
        bad.append(f"grade_band={gb!r} 不在 {sorted(GRADE_BANDS)}")
    if lv not in LEVELS:
        bad.append(f"level={lv!r} 不在 {sorted(LEVELS)}")
    rep.add("K-04", not bad, "；".join(bad) if bad else f"grade_band={gb} level={lv}")

    # ── K-05 情境硬规则 ─────────────────────────────
    sc = course.get("style_config") or {}
    cr = sc.get("context_required")
    if not isinstance(sc, dict):
        rep.add("K-05", False, "style_config 不是对象")
    elif cr is None:
        rep.add("K-05", None, "未设 context_required：职教课程的命题情境硬规则会失效，AI 可能出去情境化的题")
    elif not isinstance(cr, bool):
        rep.add("K-05", False, f"context_required 必须是布尔值，实际 {type(cr).__name__}")
    else:
        rep.add("K-05", True, f"context_required={cr}")

    # ── K-06 parts ─────────────────────────────────
    if parts:
        if not all(isinstance(p, dict) for p in parts):
            rep.add("K-06", False, "parts 里存在非对象元素")
        else:
            pseq = [p.get("seq") for p in parts]
            if not all(isinstance(v, int) for v in pseq):
                rep.add("K-06", False, f"parts[].seq 存在非整数：{pseq}")
            else:
                ok, why = _seqs_continuous(pseq)
                rep.add("K-06", ok, f"parts 篇号 {why}")
    else:
        rep.add("K-06", True, "无 parts（教材不分篇），合法")

    part_seqs = {p.get("seq") for p in parts if isinstance(p, dict)}

    # ── K-07 章号连续 ───────────────────────────────
    ch_seqs = [c.get("seq") for c in chapters]
    if not all(isinstance(v, int) for v in ch_seqs):
        rep.add("K-07", False, f"chapters[].seq 存在非整数：{ch_seqs}")
    else:
        ok, why = _seqs_continuous(ch_seqs)
        rep.add("K-07", ok, f"章号 {why}（全书连续）")

    # ── 逐层遍历收集问题 ─────────────────────────────
    code_errors: list[str] = []
    code_len_errors: list[str] = []
    part_ref_errors: list[str] = []
    all_codes: list[str] = []
    node_names: list[str] = []
    task_seq_errors: list[str] = []
    node_seq_errors: list[str] = []
    entries_type_errors: list[str] = []
    entries_empty: list[str] = []
    thin_nodes: list[str] = []
    context_hits: list[str] = []
    decor_hits: list[str] = []
    num_hits: list[str] = []
    name_long: list[str] = []
    noncontent: list[str] = []
    totals = {"chapters": len(chapters), "tasks": 0, "nodes": 0, "entries": 0}

    for c in chapters:
        if not isinstance(c, dict):
            code_errors.append(f"章元素不是对象：{c!r}")
            continue
        cseq = c.get("seq")
        cc_expect = f"{cc}-C{cseq:02d}" if isinstance(cseq, int) else "?"
        if c.get("code") != cc_expect:
            code_errors.append(f"章 code={c.get('code')!r}，应为 {cc_expect!r}")
        all_codes.append(str(c.get("code") or ""))
        if len(str(c.get("code") or "")) > 80:
            code_len_errors.append(f"章 code 超 80 字符：{c.get('code')}")
        if len(str(c.get("name") or "")) > NAME_HARD:
            name_long.append(f"章名 {len(str(c['name']))} 字：{str(c['name'])[:20]}…")
        elif len(str(c.get("name") or "")) > CHAPTER_NAME_SOFT:
            name_long.append(f"章名 {len(str(c['name']))} 字（> {CHAPTER_NAME_SOFT} 偏长）")

        pseq = c.get("part_seq")
        if pseq is not None and parts and pseq not in part_seqs:
            part_ref_errors.append(f"章 {cseq} 的 part_seq={pseq} 在 parts 里不存在")

        tasks = c.get("tasks") or []
        if not isinstance(tasks, list):
            task_seq_errors.append(f"章 {cseq} 的 tasks 不是数组")
            continue
        t_seqs = [t.get("seq") for t in tasks if isinstance(t, dict)]
        if len(t_seqs) != len(tasks):
            task_seq_errors.append(f"章 {cseq} 的 tasks 里有非对象元素")
        elif not all(isinstance(v, int) for v in t_seqs):
            task_seq_errors.append(f"章 {cseq} 的 task.seq 存在非整数：{t_seqs}")
        else:
            ok, why = _seqs_continuous(t_seqs)
            if not ok:
                task_seq_errors.append(f"章 {cseq} 的 task.seq {why}（须章内从 1 重排）")
        totals["tasks"] += len(tasks)

        for t in tasks:
            if not isinstance(t, dict):
                continue
            tseq = t.get("seq")
            tc_expect = (f"{cc}-C{cseq:02d}-T{tseq:02d}"
                         if isinstance(cseq, int) and isinstance(tseq, int) else "?")
            if t.get("code") != tc_expect:
                code_errors.append(f"任务 code={t.get('code')!r}，应为 {tc_expect!r}")
            all_codes.append(str(t.get("code") or ""))
            tname = str(t.get("name") or "")
            if len(tname) > NAME_HARD:
                name_long.append(f"任务名 {len(tname)} 字：{tname[:20]}…")
            elif len(tname) > TASK_NAME_SOFT:
                name_long.append(f"任务名 {len(tname)} 字（> {TASK_NAME_SOFT} 偏长）：{tname[:20]}")
            if NON_CONTENT_PAT.search(tname):
                noncontent.append(f"任务名含非正文标题：{tname}")

            kns = t.get("knowledge") or []
            if not isinstance(kns, list):
                node_seq_errors.append(f"任务 {t.get('code')} 的 knowledge 不是数组")
                continue
            # ★ `knowledge: []` 是**合法**的骨架形态（提示词第八节：先出层级、
            #   再逐章补知识点）。空数组不参与连续性判断，否则骨架包永远红。
            #   注意与「章没有任务」不同：任务层是组卷最小粒度，空任务列表是真错。
            if not kns:
                continue
            k_seqs = [k.get("seq") for k in kns if isinstance(k, dict)]
            if len(k_seqs) != len(kns):
                node_seq_errors.append(f"任务 {t.get('code')} 的 knowledge 里有非对象元素")
            elif not all(isinstance(v, int) for v in k_seqs):
                node_seq_errors.append(f"任务 {t.get('code')} 的 knowledge.seq 存在非整数：{k_seqs}")
            else:
                ok, why = _seqs_continuous(k_seqs)
                if not ok:
                    node_seq_errors.append(
                        f"任务 {t.get('code')} 的 knowledge.seq {why}（须任务内从 1 起）")
            totals["nodes"] += len(kns)

            for k in kns:
                if not isinstance(k, dict):
                    continue
                kseq = k.get("seq")
                kc_expect = (f"{cc}-C{cseq:02d}-T{tseq:02d}-K{kseq:02d}"
                             if all(isinstance(v, int) for v in (cseq, tseq, kseq)) else "?")
                if k.get("code") != kc_expect:
                    code_errors.append(f"知识点 code={k.get('code')!r}，应为 {kc_expect!r}")
                all_codes.append(str(k.get("code") or ""))

                kname = str(k.get("name") or "")
                node_names.append(kname)
                if not kname.strip():
                    name_long.append(f"知识点 {k.get('code')} 名称为空")
                elif len(kname) > NAME_HARD:
                    name_long.append(f"知识点名 {len(kname)} 字：{kname[:20]}…")
                elif len(kname) > NODE_NAME_SOFT:
                    name_long.append(f"知识点名 {len(kname)} 字（> {NODE_NAME_SOFT} 粒度过粗）：{kname}")

                ents = k.get("entries")
                if not isinstance(ents, list):
                    entries_type_errors.append(
                        f"知识点 {k.get('code')} 的 entries 不是数组（实际 {type(ents).__name__}）")
                    continue
                if not ents:
                    entries_empty.append(str(k.get("code")))
                    continue
                totals["entries"] += len(ents)
                if len(ents) < 2:
                    thin_nodes.append(f"{k.get('code')}({len(ents)} 条)")

                for i, e in enumerate(ents):
                    if not isinstance(e, str):
                        entries_type_errors.append(
                            f"知识点 {k.get('code')} 第 {i+1} 条不是字符串"
                            f"（实际 {type(e).__name__}；加载器会把它当正文直接写库）")
                        continue
                    if not e.strip():
                        entries_empty.append(f"{k.get('code')}#{i+1}")
                        continue
                    if CONTEXT_PAT.search(e):
                        context_hits.append(f"{k.get('code')}#{i+1} 命中「{CONTEXT_PAT.search(e).group(0)}」")
                    if DECOR_PAT.match(e.strip()):
                        decor_hits.append(f"{k.get('code')}#{i+1} 以版式符号开头「{e.strip()[:12]}」")
                    elif NUM_PREFIX_PAT.match(e):
                        num_hits.append(f"{k.get('code')}#{i+1} 以阿拉伯序号开头「{e.strip()[:12]}」")

    # ── K-08 编码格式 ───────────────────────────────
    rep.add("K-08", not code_errors,
            "全部编码与位置一致" if not code_errors
            else f"{len(code_errors)} 处不一致，前 5 条：" + "；".join(code_errors[:5]))

    # ── K-09 编码长度 ───────────────────────────────
    longest = max((len(c) for c in all_codes), default=0)
    rep.add("K-09", not code_len_errors,
            f"最长 {longest} 字符（上限 80）" if not code_len_errors
            else "；".join(code_len_errors[:5]))

    # ── K-10 编码唯一 ───────────────────────────────
    dups = sorted({c for c in all_codes if all_codes.count(c) > 1})
    rep.add("K-10", not dups,
            f"全局唯一，共 {len(all_codes)} 条编码" if not dups
            else f"重复编码 {dups[:8]}（撞 uq_knowledge_node_org_code，整事务回滚）")

    # ── K-11 知识点名跨任务唯一 ★最关键 ─────────────
    ndup = sorted({n for n in node_names if node_names.count(n) > 1})
    rep.add("K-11", not ndup,
            f"全局唯一，共 {len(node_names)} 个知识点" if not ndup
            else (f"跨任务同名 {ndup[:8]}（撞 uq_task_knowledge_primary："
                  f"加载器对每个任务都写 is_primary=True，第二条必炸）"))

    # ── K-12 章号 / 任务号 / 知识点号连续性 ──────────
    rep.add("K-12", not task_seq_errors,
            "任务号在每章内从 1 连续" if not task_seq_errors
            else "；".join(task_seq_errors[:5]))
    rep.add("K-13", (None if totals["nodes"] == 0 else True) if not node_seq_errors else False,
            "骨架阶段无知识点，本项暂不适用" if (totals["nodes"] == 0 and not node_seq_errors)
            else ("知识点号在每任务内从 1 连续" if not node_seq_errors
                  else "；".join(node_seq_errors[:5])))

    # ── K-14 篇引用 ─────────────────────────────────
    #
    # ★ 加载器**根本不读** `parts`（它只用 `chapter.part_seq/part_name`），
    #   所以「有 part_seq 却没 parts」不会让入库失败 —— 但那份 `parts`
    #   就成了谁也不知道对不对的装饰，教研核对篇名时会被它误导。
    #   按 WARN 报，不按 FAIL。
    orphan_parts = [f"章 {c.get('seq')} 声明了 part_seq={c.get('part_seq')}"
                    for c in chapters
                    if isinstance(c, dict) and c.get("part_seq") is not None and not parts]
    if part_ref_errors:
        rep.add("K-14", False, "；".join(part_ref_errors[:5]))
    elif orphan_parts:
        rep.add("K-14", None,
                f"{len(orphan_parts)} 章声明了 part_seq 但没给 parts 数组"
                f"（加载器不读 parts，不影响入库；但篇名无从核对）")
    else:
        rep.add("K-14", True, "篇引用可解析")

    # ── K-15 entries 类型与空值 ─────────────────────
    rep.add("K-15", not entries_type_errors,
            "entries 全为字符串数组" if not entries_type_errors
            else "；".join(entries_type_errors[:5]))
    rep.add("K-16", not entries_empty,
            "无空条目" if not entries_empty else f"空条目：{entries_empty[:8]}")

    # ── K-17 meta.counts 对账 ───────────────────────
    counts = (pack.get("meta") or {}).get("counts") or {}
    if not isinstance(counts, dict) or not counts:
        rep.add("K-17", None, "meta.counts 缺失：不影响入库，但入库脚本会打印一份 0 的统计，看不出漏章")
    else:
        # ★ `meta.counts` 的键名是 `knowledge_nodes` / `knowledge_entries`，
        #   与内部统计用的 `nodes` / `entries` **不同名**。按内部名去取会
        #   让这一项恒 FAIL（实测第一版就是这样），必须显式映射。
        CNT_KEY = {
            "chapters": "chapters", "tasks": "tasks",
            "nodes": "knowledge_nodes", "entries": "knowledge_entries",
        }
        diff = {k: (counts.get(CNT_KEY[k]), totals[k]) for k in totals
                if counts.get(CNT_KEY[k]) != totals[k]}
        if "parts" in counts and counts["parts"] != len(parts):
            diff["parts"] = (counts["parts"], len(parts))
        rep.add("K-17", not diff,
                "五个计数与实际一致" if not diff
                else f"不一致（声明/实际）：{diff}")

    # ── K-18 条目依赖上下文 ─────────────────────────
    rep.add("K-18", None if context_hits else True,
            "无依赖上下文的表述" if not context_hits
            else f"{len(context_hits)} 条脱离教材就看不懂：" + "；".join(context_hits[:5]))

    # ── K-19 版式符号 ───────────────────────────────
    rep.add("K-19", None if decor_hits else True,
            "无 Markdown/项目符号残留" if not decor_hits
            else f"{len(decor_hits)} 条以版式符号开头：" + "；".join(decor_hits[:5]))
    rep.add("K-20", None if num_hits else True,
            "无阿拉伯序号开头" if not num_hits
            else f"{len(num_hits)} 条以「1.」开头（步骤语境下可保留）：" + "；".join(num_hits[:3]))

    # ── K-21 名称长度 ───────────────────────────────
    rep.add("K-21", None if name_long else True,
            "名称长度合规" if not name_long
            else f"{len(name_long)} 处超风格上限：" + "；".join(name_long[:5]))

    # ── K-22 非正文标题混入 ─────────────────────────
    rep.add("K-22", None if noncontent else True,
            "无「思考与练习」类标题混入" if not noncontent else "；".join(noncontent[:5]))

    # ── K-23 每个知识点 ≥2 条依据 ───────────────────
    #
    # ★ 骨架阶段（knowledge 全为空数组）节点数为 0，此时「全部 ≥2 条」
    #   是个**真命题但零信息**的结论，会让人误以为内容已经到位。
    #   分开报，说清当前在哪一阶段。
    if totals["nodes"] == 0:
        rep.add("K-23", None,
                "尚无知识点（骨架阶段）：章/任务层级已定型，"
                "按提示词第二步逐章补 knowledge 后再跑本项")
    else:
        n_nodes = totals["nodes"]
        ratio = len(thin_nodes) * 100 // n_nodes
        if not thin_nodes:
            rep.add("K-23", True,
                    f"全部知识点 ≥2 条依据（共 {totals['entries']} 条）")
        elif ratio > 20:
            rep.add("K-23", False,
                    f"{len(thin_nodes)}/{totals['nodes']}（{ratio}%）知识点只有 1 条依据，"
                    f"超过 20% 上限；界面会大面积显示「知识库不足」")
        else:
            rep.add("K-23", None,
                    f"{len(thin_nodes)}/{totals['nodes']}（{ratio}%）知识点只有 1 条依据："
                    + "；".join(thin_nodes[:5]))

    # ── K-24 条目重复 ───────────────────────────────
    #
    # ★ 同一句话挂在两个知识点下，说明这一条被抄了两遍来凑「≥2 条依据」。
    #   库层不会拦（`knowledge_entry` 只按 `(org, chapter, title)` 更新），
    #   后果是同一段文本被两次召回，AI 命题时会把重复当权重。
    ent_counter: dict[str, list[str]] = {}
    for ch in chapters:
        for t in (ch.get("tasks") or []):
            for k in (t.get("knowledge") or []):
                for e in (k.get("entries") or []):
                    if isinstance(e, str) and e.strip():
                        ent_counter.setdefault(e.strip(), []).append(str(k.get("code")))
    dup_entries = {e: w for e, w in ent_counter.items() if len(w) > 1}
    rep.add("K-24", None if dup_entries else True,
            f"无重复表述（{len(ent_counter)} 条去重后唯一）" if not dup_entries
            else f"{len(dup_entries)} 句被抄到多个知识点下："
                 + "；".join(f"{e[:24]}… → {w}" for e, w in list(dup_entries.items())[:3]))

    # ── K-25 条目长度 ───────────────────────────────
    #
    # ★ 过短（< 12 字）多半是「如图 X-X 所示」这类残句或半句话；
    #   过长（> 90 字）多半是一句里塞了三四件事，命题时切不开。
    #   两者都不影响入库，但会直接影响 AI 命题质量，按 WARN 报。
    too_short = [(str(k.get("code")), e) for ch in chapters
                 for t in (ch.get("tasks") or [])
                 for k in (t.get("knowledge") or [])
                 for e in (k.get("entries") or [])
                 if isinstance(e, str) and 0 < len(e.strip()) < 12]
    too_long = [(str(k.get("code")), len(e)) for ch in chapters
                for t in (ch.get("tasks") or [])
                for k in (t.get("knowledge") or [])
                for e in (k.get("entries") or [])
                if isinstance(e, str) and len(e.strip()) > 90]
    if too_short or too_long:
        rep.add("K-25", None,
                f"过短 {len(too_short)} 条（<12 字，多为残句）"
                + (f"如 {too_short[0][0]}「{too_short[0][1][:16]}」" if too_short else "")
                + f"；过长 {len(too_long)} 条（>90 字，一句塞多件事）"
                + (f"如 {too_long[0][0]}（{too_long[0][1]} 字）" if too_long else ""))
    else:
        rep.add("K-25", True, "条目长度在 12–90 字之间，无残句、无超长句")

    # ── K-26 单任务知识点密度 ───────────────────────
    #
    # ★ 规则 11 按任务类型分档：理论类 8–11 个、量具/操作类 10–14 个。
    #   取并集 3–14 做粗略护栏：超出上限多半把课后练习、图注也拆成了知识点；
    #   少于下限多半把整节当成一个点，组卷时抽不出单点题。
    #   骨架阶段（knowledge 为空）与不填写的章不参与，否则会刷屏。
    sparse, dense, checked = [], [], 0
    for ch in chapters:
        for t in (ch.get("tasks") or []):
            kns = t.get("knowledge") or []
            if not isinstance(kns, list) or not kns:
                continue
            checked += 1
            if len(kns) < 3:
                sparse.append(f"{t.get('code')}({len(kns)})")
            elif len(kns) > 14:
                dense.append(f"{t.get('code')}({len(kns)})")
    if sparse or dense:
        rep.add("K-26", None,
                f"已填 {checked} 个任务中："
                + (f"{len(sparse)} 个不足 3 个知识点 {sparse[:3]}" if sparse else "无过疏任务")
                + "；"
                + (f"{len(dense)} 个超过 14 个 {dense[:3]}" if dense else "无过密任务"))
    else:
        rep.add("K-26", True, f"已填 {checked} 个任务，知识点数均在 3–14 之间")

    print()
    print("=" * 78)
    print(f"知识体系包校验 · {path.name}")
    print(f"章 {totals['chapters']} / 任务 {totals['tasks']} / "
          f"知识点 {totals['nodes']} / 条目 {totals['entries']}")
    print("=" * 78)
    print()
    rep.dump()

    fails = rep.count("FAIL") + (rep.count("WARN") if args.strict else 0)
    if fails:
        print()
        print(f"  结论：不可入库（{fails} 项未通过"
              + ("，含 WARN 因 --strict" if args.strict else "") + "）")
        return 1
    print()
    print("  结论：格式合格，可入库"
          + ("（有 WARN，建议先复核）" if rep.count("WARN") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
