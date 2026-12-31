"""知识体系分章 JSON 包 · 清洗 / 合并 / 26 项质检 / 幂等入库（单一事实源）。

★★ AGENTS.md「单一事实源」：本模块是**唯一**实现。
   `scripts/import_course_pack.py`、`scripts/check_knowledge_pack.py`
   与 Web 端点 `POST /api/v1/knowledge/courses/import-pack/{preview,commit}/`
   都调用这里，不另写第二套校验或入库代码。

★ 本模块**顶层不导入 Django**：命令行质检脚本可在不配置
  `DJANGO_SETTINGS_MODULE` 的情况下 `import apps.knowledge.pack_import_service`。
  Django 模型只在 `import_pack_to_db()` 内部延迟导入。

支持两种输入：
1. `course.json` + 若干分章 `.json`（如 `01_项目一.json`）——内存合并、自动生成编码；
2. 单个已合并的标准知识体系包 `.json`（含 `meta` / `course` / `chapters`）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

# ══════════════════════════════════════════════════════════════
#  常量（与 check_knowledge_pack.py 原口径逐条一致）
# ══════════════════════════════════════════════════════════════

#: 与 `apps/org/models.py: CODE_VALIDATOR` 同一条正则（1–80 位）
CODE_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff._-]{0,79}$")

#: `GradeBand` / `MajorLevel` 的合法取值（真源是 `apps/common/constants.py`）
GRADE_BANDS = {
    "PRIMARY", "JUNIOR", "SENIOR",
    "SECONDARY_VOCATIONAL", "HIGHER_VOCATIONAL",
}
LEVELS = {"SECONDARY", "HIGHER"}

#: 硬上限（`knowledge_node.name` = 200，但 `NodeCreateSerializer` 是 100；走 API 时 100 才是真实上限）
NAME_HARD = 100
#: 风格上限（超出说明粒度太粗或名字是半句话）
CHAPTER_NAME_SOFT = 30
TASK_NAME_SOFT = 30
NODE_NAME_SOFT = 20

#: 允许的顶层键。多出来的键**不报错**（加载器只读固定键），但列出来提醒
TOP_KEYS_REQUIRED = ("meta", "course", "chapters")
#: `edges` 是分章合并产生的图谱边数组（加载器读取），同样视为合法可选键
TOP_KEYS_OPTIONAL = ("parts", "issues", "edges")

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

#: Web 上传上限（防误传整本教材或超大文件把 worker 拖死）
MAX_PACK_FILES = 200
MAX_PACK_BYTES = 5 * 1024 * 1024

#: 预览返回前几章目录树
MAX_PREVIEW_CHAPTERS = 3


# ══════════════════════════════════════════════════════════════
#  异常与报告
# ══════════════════════════════════════════════════════════════


class PackFormatError(ValueError):
    """JSON 解析失败或分章包结构缺失。带文件名 / 行号 / 列号，供前端高亮。"""

    def __init__(
        self,
        message: str,
        *,
        filename: str | None = None,
        line: int | None = None,
        col: int | None = None,
    ) -> None:
        super().__init__(message)
        self.filename = filename
        self.line = line
        self.col = col


class PackCheckReport:
    """三态结果收集器（PASS / WARN / FAIL）。"""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def add(
        self,
        code: str,
        ok: bool | None,
        detail: str,
        *,
        file: str | None = None,
        line: int | None = None,
        col: int | None = None,
    ) -> None:
        """`ok=None` 表示 WARN。"""
        state = "WARN" if ok is None else ("PASS" if ok else "FAIL")
        row: dict[str, Any] = {"code": code, "state": state, "detail": detail}
        if file:
            row["file"] = file
        if line is not None:
            row["line"] = line
        if col is not None:
            row["col"] = col
        self.rows.append(row)

    def count(self, state: str) -> int:
        return sum(1 for r in self.rows if r["state"] == state)

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": list(self.rows),
            "total": len(self.rows),
            "pass": self.count("PASS"),
            "warn": self.count("WARN"),
            "fail": self.count("FAIL"),
        }


# ══════════════════════════════════════════════════════════════
#  清洗与解析
# ══════════════════════════════════════════════════════════════


def clean_json_text(raw: str) -> str:
    """剥离大模型输出中常见的 Markdown 代码围栏、前后废话与尾逗号。"""
    text = raw.lstrip("\ufeff").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, flags=re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    text = re.sub(r",\s*([\]}])", r"\1", text)
    return text


def parse_json_payload(raw: str, *, filename: str) -> dict[str, Any]:
    """清洗并解析单个 JSON 文本。失败抛 `PackFormatError`（带文件/行/列）。"""
    cleaned = clean_json_text(raw)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise PackFormatError(
            f"{filename} JSON 解析失败（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}），"
            "请检查引号、括号或逗号是否完整。",
            filename=filename,
            line=exc.lineno,
            col=exc.colno,
        ) from exc
    if not isinstance(data, dict):
        raise PackFormatError(
            f"{filename} 顶层必须是 JSON 对象（{{...}}），实际为 {type(data).__name__}",
            filename=filename,
        )
    return data


def parse_json_file(path: Path) -> dict[str, Any]:
    """读文件并解析。保留给命令行脚本。"""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PackFormatError(f"{path.name} 不是 UTF-8 文本：{exc}", filename=path.name) from exc
    return parse_json_payload(raw, filename=path.name)


# ══════════════════════════════════════════════════════════════
#  合并与自动编码
# ══════════════════════════════════════════════════════════════


def _normalize_entries(
    raw_entries: list[Any],
) -> tuple[list[str], list[dict[str, Any]]]:
    """返回 (给 check_knowledge_pack 的纯文本列表, 完整结构化条目列表)。"""
    plain: list[str] = []
    structured: list[dict[str, Any]] = []
    for item in raw_entries or []:
        if isinstance(item, str):
            s = item.strip()
            if s:
                plain.append(s)
                structured.append({"content": s, "entry_type": "CONCEPT", "source_ref": ""})
        elif isinstance(item, dict):
            c = str(item.get("content") or "").strip()
            if c:
                plain.append(c)
                structured.append({
                    "title": str(item.get("title") or "").strip(),
                    "content": c,
                    "entry_type": str(item.get("entry_type") or "CONCEPT").strip() or "CONCEPT",
                    "source_ref": str(item.get("source_ref") or "").strip(),
                })
    return plain, structured


def merge_chapter_documents(
    course_doc: dict[str, Any],
    chapter_docs: dict[str, dict[str, Any]],
    *,
    source_name: str = "",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把 `course.json` 骨架与分章文档合并成标准知识体系包。

    返回 (pack, 图谱边列表)。chapter_docs 键为文件名，用于错误定位。
    """
    course = dict(course_doc.get("course") or {})
    code = str(course.get("code") or "").strip()
    if not code:
        raise PackFormatError("course.json 中 course.code 不能为空", filename="course.json")
    course.setdefault("grade_band", "SECONDARY_VOCATIONAL")
    course.setdefault("level", "SECONDARY")
    course.setdefault("style_config", {})

    skeleton_ch = {
        int(c["seq"]): c
        for c in (course_doc.get("chapters") or [])
        if isinstance(c, dict) and "seq" in c
    }

    chapters_raw: list[dict[str, Any]] = []
    all_edges: list[dict[str, Any]] = []
    for fname in sorted(chapter_docs):
        ch_d = chapter_docs[fname]
        if "chapter_seq" not in ch_d and "seq" not in ch_d:
            raise PackFormatError(f"{fname} 缺少 chapter_seq 字段", filename=fname)
        cseq = int(ch_d.get("chapter_seq") or ch_d.get("seq"))
        skel = skeleton_ch.get(cseq, {})
        cname = str(ch_d.get("chapter_name") or ch_d.get("name") or skel.get("name") or "").strip()
        pseq = ch_d.get("part_seq", skel.get("part_seq"))
        pname = str(ch_d.get("part_name") or skel.get("part_name") or "").strip()
        chapters_raw.append({
            "seq": cseq,
            "name": cname,
            "part_seq": int(pseq) if pseq not in (None, "") else None,
            "part_name": pname,
            "tasks": ch_d.get("tasks") or [],
        })
        for e in ch_d.get("edges") or []:
            if isinstance(e, dict) and e.get("from") and e.get("to"):
                all_edges.append({
                    "from": str(e["from"]).strip(),
                    "to": str(e["to"]).strip(),
                    "relation": str(e.get("relation") or "PREREQUISITE").strip().upper(),
                })

    chapters_raw.sort(key=lambda x: x["seq"])

    parts_map: dict[int, str] = {}
    chapters_out: list[dict[str, Any]] = []
    total_tasks = 0
    total_nodes = 0
    total_entries = 0

    for ch in chapters_raw:
        cseq = ch["seq"]
        c_code = f"{code}-C{cseq:02d}"
        ch_obj: dict[str, Any] = {
            "seq": cseq,
            "name": ch["name"],
            "code": c_code,
            "tasks": [],
        }
        if ch["part_seq"] is not None:
            ch_obj["part_seq"] = ch["part_seq"]
            ch_obj["part_name"] = ch["part_name"]
            parts_map[ch["part_seq"]] = ch["part_name"]

        tasks_sorted = sorted(ch["tasks"], key=lambda t: int(t.get("seq", 0)))
        for t in tasks_sorted:
            tseq = int(t["seq"])
            t_code = f"{c_code}-T{tseq:02d}"
            total_tasks += 1
            kns_sorted = sorted(t.get("knowledge") or [], key=lambda k: int(k.get("seq", 0)))
            k_out: list[dict[str, Any]] = []
            for k in kns_sorted:
                kseq = int(k["seq"])
                k_code = f"{t_code}-K{kseq:02d}"
                total_nodes += 1
                plain_entries, struct_entries = _normalize_entries(k.get("entries") or [])
                total_entries += len(plain_entries)
                k_item: dict[str, Any] = {
                    "seq": kseq,
                    "name": str(k.get("name") or "").strip(),
                    "code": k_code,
                    "entries": plain_entries,
                    "entry_items": struct_entries,
                }
                if k.get("exam_weight") not in (None, ""):
                    k_item["exam_weight"] = float(k["exam_weight"])
                k_out.append(k_item)
            ch_obj["tasks"].append({
                "seq": tseq,
                "name": str(t.get("name") or "").strip(),
                "code": t_code,
                "knowledge": k_out,
            })
        chapters_out.append(ch_obj)

    parts_out = [{"seq": s, "name": parts_map[s]} for s in sorted(parts_map)]

    pack: dict[str, Any] = {
        "meta": {
            "source_file": (
                (course.get("textbook") or {}).get("name")
                or source_name
                or "课程包"
            ),
            "course_code": code,
            "stage": "COMPLETE",
            "counts": {
                "parts": len(parts_out),
                "chapters": len(chapters_out),
                "tasks": total_tasks,
                "knowledge_nodes": total_nodes,
                "knowledge_entries": total_entries,
            },
        },
        "course": course,
        "chapters": chapters_out,
    }
    if parts_out:
        pack["parts"] = parts_out
    if all_edges:
        pack["edges"] = all_edges
    return pack, all_edges


def merge_folder_to_pack(folder: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """合并文件夹下的 course.json 与分章 JSON（命令行入口沿用）。"""
    folder = Path(folder)
    course_file = folder / "course.json"
    if not course_file.exists():
        raise PackFormatError(f"文件夹 {folder} 缺少 course.json", filename="course.json")
    course_doc = parse_json_file(course_file)
    chapter_files = sorted(
        p for p in folder.glob("*.json")
        if p.name != "course.json" and not p.name.endswith("-知识体系包.json")
    )
    if not chapter_files:
        raise PackFormatError(f"文件夹 {folder} 中未找到任何分章 .json 文件")
    chapter_docs = {p.name: parse_json_file(p) for p in chapter_files}
    return merge_chapter_documents(course_doc, chapter_docs, source_name=folder.name)


def _looks_like_merged_pack(doc: dict[str, Any]) -> bool:
    """单文件是否已是合并好的知识体系包。"""
    return "course" in doc and "chapters" in doc and isinstance(doc.get("chapters"), list)


def _guess_role(name: str) -> str:
    if name == "course.json":
        return "course"
    if name.endswith("-知识体系包.json"):
        return "pack"
    return "chapter"


def merge_pack_documents(
    docs: dict[str, str],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """把上传的多个文件（文件名 → 原始文本）合并为标准知识体系包。

    返回 `(pack, edges, files)`；`files` 每项 `{name, role, ok: True}`。
    结构不合法抛 `PackFormatError`。
    """
    if not docs:
        raise PackFormatError("没有收到任何 .json 文件")

    parsed: dict[str, dict[str, Any]] = {}
    for fname in sorted(docs):
        if len(docs[fname].encode("utf-8")) > MAX_PACK_BYTES:
            raise PackFormatError(
                f"{fname} 超过单文件上限 {MAX_PACK_BYTES // 1024 // 1024}MB",
                filename=fname,
            )
        parsed[fname] = parse_json_payload(docs[fname], filename=fname)

    # ── 情形 1：单个已合并知识体系包 ──
    if len(parsed) == 1:
        only_name, only_doc = next(iter(parsed.items()))
        if _looks_like_merged_pack(only_doc) and (
            "meta" in only_doc or only_name != "course.json"
        ):
            files = [{"name": only_name, "role": "pack", "ok": True}]
            return only_doc, list(only_doc.get("edges") or []), files

    # ── 情形 2：course.json + 分章 JSON ──
    if "course.json" not in parsed:
        raise PackFormatError(
            "缺少 course.json（需要 course.json + 分章 JSON，或单个已合并知识体系包）",
            filename="course.json",
        )
    chapter_docs = {
        name: doc for name, doc in parsed.items()
        if name != "course.json" and not name.endswith("-知识体系包.json")
    }
    if not chapter_docs:
        raise PackFormatError(
            "未找到任何分章 .json 文件（除 course.json 外至少上传一个分章文件）",
            filename="course.json",
        )
    if len(parsed) > MAX_PACK_FILES:
        raise PackFormatError(f"文件数超过上限 {MAX_PACK_FILES}")

    pack, edges = merge_chapter_documents(parsed["course.json"], chapter_docs)
    files = [
        {"name": name, "role": _guess_role(name), "ok": True}
        for name in sorted(parsed)
    ]
    return pack, edges, files


# ══════════════════════════════════════════════════════════════
#  26 项入库前质检（K-01 ~ K-26）
# ══════════════════════════════════════════════════════════════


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


def run_pack_checks(
    pack: dict[str, Any], *, expected_course_code: str | None = None
) -> PackCheckReport:
    """对标准知识体系包执行 K-01 ~ K-26 共 26 项质检。

    `expected_course_code` 为 None 时取包内 `course.code`（Web 导入场景）。
    """
    rep = PackCheckReport()
    raw_bytes = len(json.dumps(pack, ensure_ascii=False).encode("utf-8"))
    rep.add("K-01", True, f"JSON 可解析，顶层为对象，{raw_bytes} 字节")

    # ── K-02 顶层键 ─────────────────────────────────
    missing = [k for k in TOP_KEYS_REQUIRED if k not in pack]
    if missing:
        rep.add("K-02", False, f"缺顶层键：{missing}")
        return rep
    extra = [k for k in pack if k not in TOP_KEYS_REQUIRED + TOP_KEYS_OPTIONAL]
    rep.add(
        "K-02",
        True,
        f"必需键齐备；可选键 {[k for k in TOP_KEYS_OPTIONAL if k in pack]}"
        + (f"；未识别键 {extra}（不影响入库，仅提示）" if extra else ""),
    )

    course = pack["course"]
    chapters = pack["chapters"]
    parts = pack.get("parts") or []

    # ── K-03 课程编码 ───────────────────────────────
    if not isinstance(course, dict):
        rep.add("K-03", False, "course 不是对象")
        return rep
    cc = str(course.get("code") or "").strip()
    if not cc:
        rep.add("K-03", False, "course.code 为空：它是全部知识点编码的前缀")
    elif not CODE_RE.match(cc):
        rep.add(
            "K-03",
            False,
            f"course.code={cc!r} 不符合编码正则（字母/数字/中文/._-，1–80 位，不能以 . 或 - 开头）",
        )
    elif expected_course_code is not None and cc != expected_course_code:
        rep.add(
            "K-03",
            False,
            f"course.code={cc!r} 与期望前缀 {expected_course_code!r} 不一致"
            "（编码前缀错了整棵树都要重编）",
        )
    else:
        rep.add("K-03", True, f"course.code={cc}")

    if not isinstance(chapters, list):
        rep.add("K-07", False, "chapters 不是数组")
        return rep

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
    cr = sc.get("context_required") if isinstance(sc, dict) else None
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
    ch_seqs = [c.get("seq") if isinstance(c, dict) else None for c in chapters]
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
            tc_expect = (
                f"{cc}-C{cseq:02d}-T{tseq:02d}"
                if isinstance(cseq, int) and isinstance(tseq, int) else "?"
            )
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
            # `knowledge: []` 是合法的骨架形态，不参与连续性判断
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
                        f"任务 {t.get('code')} 的 knowledge.seq {why}（须任务内从 1 起）"
                    )
            totals["nodes"] += len(kns)

            for k in kns:
                if not isinstance(k, dict):
                    continue
                kseq = k.get("seq")
                kc_expect = (
                    f"{cc}-C{cseq:02d}-T{tseq:02d}-K{kseq:02d}"
                    if all(isinstance(v, int) for v in (cseq, tseq, kseq)) else "?"
                )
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
                        f"知识点 {k.get('code')} 的 entries 不是数组（实际 {type(ents).__name__}）"
                    )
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
                            f"（实际 {type(e).__name__}；加载器会把它当正文直接写库）"
                        )
                        continue
                    if not e.strip():
                        entries_empty.append(f"{k.get('code')}#{i+1}")
                        continue
                    m_ctx = CONTEXT_PAT.search(e)
                    if m_ctx:
                        context_hits.append(f"{k.get('code')}#{i+1} 命中「{m_ctx.group(0)}」")
                    if DECOR_PAT.match(e.strip()):
                        decor_hits.append(f"{k.get('code')}#{i+1} 以版式符号开头「{e.strip()[:12]}」")
                    elif NUM_PREFIX_PAT.match(e):
                        num_hits.append(f"{k.get('code')}#{i+1} 以阿拉伯序号开头「{e.strip()[:12]}」")

    # ── K-08 编码格式 ───────────────────────────────
    rep.add(
        "K-08",
        not code_errors,
        "全部编码与位置一致" if not code_errors
        else f"{len(code_errors)} 处不一致，前 5 条：" + "；".join(code_errors[:5]),
    )

    # ── K-09 编码长度 ───────────────────────────────
    longest = max((len(c) for c in all_codes), default=0)
    rep.add(
        "K-09",
        not code_len_errors,
        f"最长 {longest} 字符（上限 80）" if not code_len_errors
        else "；".join(code_len_errors[:5]),
    )

    # ── K-10 编码唯一 ───────────────────────────────
    dups = sorted({c for c in all_codes if all_codes.count(c) > 1})
    rep.add(
        "K-10",
        not dups,
        f"全局唯一，共 {len(all_codes)} 条编码" if not dups
        else f"重复编码 {dups[:8]}（撞 uq_knowledge_node_org_code，整事务回滚）",
    )

    # ── K-11 知识点名跨任务唯一 ★最关键 ─────────────
    ndup = sorted({n for n in node_names if node_names.count(n) > 1})
    rep.add(
        "K-11",
        not ndup,
        f"全局唯一，共 {len(node_names)} 个知识点" if not ndup
        else (
            f"跨任务同名 {ndup[:8]}（撞 uq_task_knowledge_primary："
            "加载器对每个任务都写 is_primary=True，第二条必炸）"
        ),
    )

    # ── K-12 章号 / 任务号 / 知识点号连续性 ──────────
    rep.add(
        "K-12",
        not task_seq_errors,
        "任务号在每章内从 1 连续" if not task_seq_errors
        else "；".join(task_seq_errors[:5]),
    )
    rep.add(
        "K-13",
        (None if totals["nodes"] == 0 else True) if not node_seq_errors else False,
        "骨架阶段无知识点，本项暂不适用" if (totals["nodes"] == 0 and not node_seq_errors)
        else ("知识点号在每任务内从 1 连续" if not node_seq_errors
              else "；".join(node_seq_errors[:5])),
    )

    # ── K-14 篇引用 ─────────────────────────────────
    orphan_parts = [
        f"章 {c.get('seq')} 声明了 part_seq={c.get('part_seq')}"
        for c in chapters
        if isinstance(c, dict) and c.get("part_seq") is not None and not parts
    ]
    if part_ref_errors:
        rep.add("K-14", False, "；".join(part_ref_errors[:5]))
    elif orphan_parts:
        rep.add(
            "K-14",
            None,
            f"{len(orphan_parts)} 章声明了 part_seq 但没给 parts 数组"
            "（加载器不读 parts，不影响入库；但篇名无从核对）",
        )
    else:
        rep.add("K-14", True, "篇引用可解析")

    # ── K-15 entries 类型与空值 ─────────────────────
    rep.add(
        "K-15",
        not entries_type_errors,
        "entries 全为字符串数组" if not entries_type_errors
        else "；".join(entries_type_errors[:5]),
    )
    rep.add(
        "K-16",
        not entries_empty,
        "无空条目" if not entries_empty else f"空条目：{entries_empty[:8]}",
    )

    # ── K-17 meta.counts 对账 ───────────────────────
    counts = (pack.get("meta") or {}).get("counts") or {}
    if not isinstance(counts, dict) or not counts:
        rep.add("K-17", None, "meta.counts 缺失：不影响入库，但入库脚本会打印一份 0 的统计，看不出漏章")
    else:
        CNT_KEY = {
            "chapters": "chapters", "tasks": "tasks",
            "nodes": "knowledge_nodes", "entries": "knowledge_entries",
        }
        diff = {
            k: (counts.get(CNT_KEY[k]), totals[k]) for k in totals
            if counts.get(CNT_KEY[k]) != totals[k]
        }
        if "parts" in counts and counts["parts"] != len(parts):
            diff["parts"] = (counts["parts"], len(parts))
        rep.add(
            "K-17",
            not diff,
            "五个计数与实际一致" if not diff
            else f"不一致（声明/实际）：{diff}",
        )

    # ── K-18 条目依赖上下文 ─────────────────────────
    rep.add(
        "K-18",
        None if context_hits else True,
        "无依赖上下文的表述" if not context_hits
        else f"{len(context_hits)} 条脱离教材就看不懂：" + "；".join(context_hits[:5]),
    )

    # ── K-19 版式符号 ───────────────────────────────
    rep.add(
        "K-19",
        None if decor_hits else True,
        "无 Markdown/项目符号残留" if not decor_hits
        else f"{len(decor_hits)} 条以版式符号开头：" + "；".join(decor_hits[:5]),
    )
    rep.add(
        "K-20",
        None if num_hits else True,
        "无阿拉伯序号开头" if not num_hits
        else f"{len(num_hits)} 条以「1.」开头（步骤语境下可保留）：" + "；".join(num_hits[:3]),
    )

    # ── K-21 名称长度 ───────────────────────────────
    rep.add(
        "K-21",
        None if name_long else True,
        "名称长度合规" if not name_long
        else f"{len(name_long)} 处超风格上限：" + "；".join(name_long[:5]),
    )

    # ── K-22 非正文标题混入 ─────────────────────────
    rep.add(
        "K-22",
        None if noncontent else True,
        "无「思考与练习」类标题混入" if not noncontent else "；".join(noncontent[:5]),
    )

    # ── K-23 每个知识点 ≥2 条依据 ───────────────────
    if totals["nodes"] == 0:
        rep.add(
            "K-23",
            None,
            "尚无知识点（骨架阶段）：章/任务层级已定型，"
            "按提示词第二步逐章补 knowledge 后再跑本项",
        )
    else:
        n_nodes = totals["nodes"]
        ratio = len(thin_nodes) * 100 // n_nodes
        if not thin_nodes:
            rep.add("K-23", True, f"全部知识点 ≥2 条依据（共 {totals['entries']} 条）")
        elif ratio > 20:
            rep.add(
                "K-23",
                False,
                f"{len(thin_nodes)}/{totals['nodes']}（{ratio}%）知识点只有 1 条依据，"
                "超过 20% 上限；界面会大面积显示「知识库不足」",
            )
        else:
            rep.add(
                "K-23",
                None,
                f"{len(thin_nodes)}/{totals['nodes']}（{ratio}%）知识点只有 1 条依据："
                + "；".join(thin_nodes[:5]),
            )

    # ── K-24 条目重复 ───────────────────────────────
    ent_counter: dict[str, list[str]] = {}
    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        for t in (ch.get("tasks") or []):
            if not isinstance(t, dict):
                continue
            for k in (t.get("knowledge") or []):
                if not isinstance(k, dict):
                    continue
                for e in (k.get("entries") or []):
                    if isinstance(e, str) and e.strip():
                        ent_counter.setdefault(e.strip(), []).append(str(k.get("code")))
    dup_entries = {e: w for e, w in ent_counter.items() if len(w) > 1}
    rep.add(
        "K-24",
        None if dup_entries else True,
        f"无重复表述（{len(ent_counter)} 条去重后唯一）" if not dup_entries
        else f"{len(dup_entries)} 句被抄到多个知识点下："
             + "；".join(f"{e[:24]}… → {w}" for e, w in list(dup_entries.items())[:3]),
    )

    # ── K-25 条目长度 ───────────────────────────────
    too_short = [
        (str(k.get("code")), e)
        for ch in chapters if isinstance(ch, dict)
        for t in (ch.get("tasks") or []) if isinstance(t, dict)
        for k in (t.get("knowledge") or []) if isinstance(k, dict)
        for e in (k.get("entries") or [])
        if isinstance(e, str) and 0 < len(e.strip()) < 12
    ]
    too_long = [
        (str(k.get("code")), len(e))
        for ch in chapters if isinstance(ch, dict)
        for t in (ch.get("tasks") or []) if isinstance(t, dict)
        for k in (t.get("knowledge") or []) if isinstance(k, dict)
        for e in (k.get("entries") or [])
        if isinstance(e, str) and len(e.strip()) > 90
    ]
    if too_short or too_long:
        rep.add(
            "K-25",
            None,
            f"过短 {len(too_short)} 条（<12 字，多为残句）"
            + (f"如 {too_short[0][0]}「{too_short[0][1][:16]}」" if too_short else "")
            + f"；过长 {len(too_long)} 条（>90 字，一句塞多件事）"
            + (f"如 {too_long[0][0]}（{too_long[0][1]} 字）" if too_long else ""),
        )
    else:
        rep.add("K-25", True, "条目长度在 12–90 字之间，无残句、无超长句")

    # ── K-26 单任务知识点密度 ───────────────────────
    sparse, dense, checked = [], [], 0
    for ch in chapters:
        if not isinstance(ch, dict):
            continue
        for t in (ch.get("tasks") or []):
            if not isinstance(t, dict):
                continue
            kns = t.get("knowledge") or []
            if not isinstance(kns, list) or not kns:
                continue
            checked += 1
            if len(kns) < 3:
                sparse.append(f"{t.get('code')}({len(kns)})")
            elif len(kns) > 14:
                dense.append(f"{t.get('code')}({len(kns)})")
    if sparse or dense:
        rep.add(
            "K-26",
            None,
            f"已填 {checked} 个任务中："
            + (f"{len(sparse)} 个不足 3 个知识点 {sparse[:3]}" if sparse else "无过疏任务")
            + "；"
            + (f"{len(dense)} 个超过 14 个 {dense[:3]}" if dense else "无过密任务"),
        )
    else:
        rep.add("K-26", True, f"已填 {checked} 个任务，知识点数均在 3–14 之间")

    return rep


def check_pack_text(
    raw: str,
    *,
    expected_course_code: str | None = None,
    filename: str = "pack.json",
) -> PackCheckReport:
    """供命令行/接口对单个 JSON 文本做「解析 + 26 项质检」。

    解析失败返回只含 K-01 FAIL 的报告（不抛异常）。
    """
    try:
        pack = parse_json_payload(raw, filename=filename)
    except PackFormatError as exc:
        rep = PackCheckReport()
        detail = str(exc)
        if exc.filename and exc.filename not in detail:
            detail = f"{exc.filename}：{detail}"
        rep.add("K-01", False, detail, file=exc.filename, line=exc.line, col=exc.col)
        return rep
    return run_pack_checks(pack, expected_course_code=expected_course_code)


# ══════════════════════════════════════════════════════════════
#  预览：统计 / 大纲 / 组装响应
# ══════════════════════════════════════════════════════════════


def pack_stats(pack: dict[str, Any]) -> dict[str, int]:
    """按实际结构统计（不读 `meta.counts`，避免被声明值掩盖漏章）。"""
    chapters = [c for c in (pack.get("chapters") or []) if isinstance(c, dict)]
    tasks = 0
    nodes = 0
    entries = 0
    for c in chapters:
        for t in (c.get("tasks") or []):
            if not isinstance(t, dict):
                continue
            tasks += 1
            for k in (t.get("knowledge") or []):
                if not isinstance(k, dict):
                    continue
                nodes += 1
                ents = k.get("entries")
                if isinstance(ents, list):
                    entries += len(ents)
    edges = [e for e in (pack.get("edges") or []) if isinstance(e, dict)]
    parts = [p for p in (pack.get("parts") or []) if isinstance(p, dict)]
    return {
        "parts": len(parts),
        "chapters": len(chapters),
        "tasks": tasks,
        "knowledge_nodes": nodes,
        "knowledge_entries": entries,
        "edges": len(edges),
    }


def build_outline(
    pack: dict[str, Any], *, max_chapters: int = MAX_PREVIEW_CHAPTERS
) -> dict[str, Any]:
    """目录树预览：前 `max_chapters` 章完整（任务 → 知识点），`chapters_total` 为总数。"""
    chapters = [c for c in (pack.get("chapters") or []) if isinstance(c, dict)]
    out: list[dict[str, Any]] = []
    for idx, c in enumerate(chapters):
        if idx >= max_chapters:
            break
        tasks_out: list[dict[str, Any]] = []
        for t in (c.get("tasks") or []):
            if not isinstance(t, dict):
                continue
            nodes_out = [
                {
                    "seq": k.get("seq"),
                    "code": k.get("code"),
                    "name": k.get("name"),
                    "entries": len(k.get("entries") or []) if isinstance(k.get("entries"), list) else 0,
                }
                for k in (t.get("knowledge") or [])
                if isinstance(k, dict)
            ]
            tasks_out.append({
                "seq": t.get("seq"),
                "code": t.get("code"),
                "name": t.get("name"),
                "knowledge": nodes_out,
            })
        out.append({
            "seq": c.get("seq"),
            "code": c.get("code"),
            "name": c.get("name"),
            "tasks": tasks_out,
        })
    return {
        "chapters": out,
        "chapters_total": len(chapters),
        "truncated": len(chapters) > len(out),
    }


def _error_payload(exc: PackFormatError, docs: dict[str, str]) -> dict[str, Any]:
    """把解析/合并错误转成与正常预览同构的响应。"""
    code = "K-01" if exc.line is not None else "K-02"
    detail = str(exc)
    # 行里已经单独带 file / line 字段，detail 不再重复文件名前缀
    if exc.filename and detail.startswith(exc.filename):
        detail = detail[len(exc.filename):].lstrip("：: ")
    item: dict[str, Any] = {"code": code, "state": "FAIL", "detail": detail}
    if exc.filename:
        item["file"] = exc.filename
    if exc.line is not None:
        item["line"] = exc.line
    if exc.col is not None:
        item["col"] = exc.col
    files = []
    for name in sorted(docs):
        bad = name == exc.filename
        files.append({
            "name": name,
            "role": _guess_role(name),
            "ok": not bad,
            "error": str(exc) if bad else None,
            "line": exc.line if bad else None,
        })
    return {
        "can_commit": False,
        "error": str(exc),
        "course": None,
        "counts": {
            "parts": 0, "chapters": 0, "tasks": 0,
            "knowledge_nodes": 0, "knowledge_entries": 0, "edges": 0,
        },
        "files": files,
        "checks": {
            "items": [item],
            "total": 1,
            "pass": 0,
            "warn": 0,
            "fail": 1,
        },
        "outline": [],
        "outline_total_chapters": 0,
        "outline_truncated": False,
    }


def prepare_pack(docs: dict[str, str], *, strict: bool = False) -> dict[str, Any]:
    """合并 + 26 项质检的纯内存准备步骤（不写库）。

    返回 `{pack, files, report, error}`：
      · 结构/解析失败：`pack=None`，`error=PackFormatError`
      · 成功：`pack` 为标准知识体系包，`report` 为 `PackCheckReport`
    """
    try:
        pack, _edges, files = merge_pack_documents(docs)
    except PackFormatError as exc:
        return {"pack": None, "files": [], "report": None, "error": exc, "_docs": docs}
    cc = str((pack.get("course") or {}).get("code") or "").strip() or None
    report = run_pack_checks(pack, expected_course_code=cc)
    if strict:
        # strict：WARN 也视为不可提交
        for row in report.rows:
            if row["state"] == "WARN":
                row["state"] = "FAIL"
                row["detail"] = f"{row['detail']}（--strict：WARN 视为 FAIL）"
    return {"pack": pack, "files": files, "report": report, "error": None}


def preview_payload(
    prep: dict[str, Any], *, max_chapters: int = MAX_PREVIEW_CHAPTERS
) -> dict[str, Any]:
    """把 `prepare_pack` 的结果组装成接口响应（JSON 安全，不含 pack 全文）。"""
    exc = prep.get("error")
    if exc is not None:
        return _error_payload(exc, prep.get("_docs") or {})
    pack = prep["pack"]
    report: PackCheckReport = prep["report"]
    course = pack.get("course") or {}
    stats = pack_stats(pack)
    outline = build_outline(pack, max_chapters=max_chapters)
    checks = report.to_dict()
    return {
        "can_commit": checks["fail"] == 0,
        "error": None,
        "course": {
            "name": course.get("name") or "",
            "code": course.get("code") or "",
            "grade_band": course.get("grade_band") or "",
            "level": course.get("level") or "",
            "textbook": course.get("textbook") or {},
            "style_config": course.get("style_config") or {},
        },
        "counts": stats,
        "files": prep.get("files") or [],
        "checks": checks,
        "outline": outline["chapters"],
        "outline_total_chapters": outline["chapters_total"],
        "outline_truncated": outline["truncated"],
    }


# ══════════════════════════════════════════════════════════════
#  终审清单导出（命令行沿用）
# ══════════════════════════════════════════════════════════════


def export_review_markdown(pack: dict[str, Any], out_path: Path) -> None:
    """导出人类可读的终审核对清单。"""
    c = pack["course"]
    cnt = pack_stats(pack)
    lines = [
        f"# 《{c['name']}》({c['code']}) 知识体系终审核对清单",
        "",
        f"- 统计：{cnt['chapters']} 章 / {cnt['tasks']} 任务 / "
        f"{cnt['knowledge_nodes']} 知识点 / {cnt['knowledge_entries']} 条知识卡",
        "",
    ]
    for ch in pack["chapters"]:
        lines.append(f"## {ch['code']} {ch['name']}")
        for t in ch.get("tasks") or []:
            lines.append(f"### {t['code']} {t['name']}")
            for k in t.get("knowledge") or []:
                lines.append(f"- **{k['code']} {k['name']}**")
                for idx, e in enumerate(k.get("entries") or [], 1):
                    lines.append(f"  {idx}. {e}")
            lines.append("")
    if pack.get("edges"):
        lines.append("## 初始知识图谱关系")
        for e in pack["edges"]:
            lines.append(f"- `{e['from']}` --[{e['relation']}]--> `{e['to']}`")
    Path(out_path).write_text("\n".join(lines), encoding="utf-8")


# ══════════════════════════════════════════════════════════════
#  幂等入库（Web commit 与命令行 --apply 共用）
# ══════════════════════════════════════════════════════════════


def import_pack_to_db(
    pack: dict[str, Any],
    *,
    org_id: int,
    major_code: str | None = None,
    major_id: int | None = None,
    owner_id: int | None,
    kind: str,
    sync_edges: bool = True,
) -> dict[str, Any]:
    """将标准知识体系包在**单个事务**内幂等写入数据库。

    幂等键：课程 (org, code, created_by) / 章 (course, seq) / 任务 (course, chapter, seq) /
    知识点 (org, code, created_by) / 知识卡 (org, course, 所属知识点, title)。
    重复导入不会产生副本；内容变化的知识卡会追加新版本快照。

    `stats` 同时保留旧的**处理总数**键（course/chapter/task/node/entry/version/
    edge_ok/edge_skipped，兼容既有验收脚本）与 `created`/`skipped` 明细。
    """
    from django.db import connection, transaction
    from apps.accounts.models import Role, User
    from apps.knowledge.models import (
        Chapter,
        Course,
        KnowledgeEdge,
        KnowledgeEntry,
        KnowledgeEntryNode,
        KnowledgeNode,
        Task,
        TaskKnowledge,
    )
    from apps.knowledge.services import KnowledgeEntryService, KnowledgeTreeService
    from apps.org.models import Major, Org

    if kind not in ("PUBLIC", "PERSONAL"):
        raise ValueError(f"kind 只能是 PUBLIC 或 PERSONAL，实际 {kind!r}")

    org = Org.objects.filter(pk=org_id).first()
    if org is None:
        raise ValueError(f"机构 id={org_id} 不存在")

    major = None
    if major_id is not None:
        major = Major.objects.filter(pk=major_id, org=org).first()
        if major is None:
            raise ValueError(f"机构 {org_id} 下找不到专业 id={major_id}（绝不静默挂空专业）")
    elif major_code:
        major = Major.objects.filter(org=org, code=major_code).first()
        if major is None:
            raise ValueError(f"机构 {org_id} 下找不到专业编码 {major_code!r}（绝不静默挂空专业）")

    if owner_id is None:
        admin_user = User.objects.filter(org=org, role=Role.ORG_ADMIN).order_by("id").first()
        owner_id = admin_user.id if admin_user else None

    stats: dict[str, Any] = {
        "course": 0, "chapter": 0, "task": 0, "node": 0,
        "entry": 0, "version": 0, "edge_ok": 0, "edge_skipped": 0,
        "created": {
            "course": 0, "chapter": 0, "task": 0, "node": 0,
            "entry": 0, "version": 0, "edge": 0,
        },
        "skipped": {
            "course": 0, "chapter": 0, "task": 0, "node": 0,
            "entry": 0, "version": 0, "edge": 0,
        },
        "warnings": [],
    }

    # PUBLIC（公共课程库）：由学校平台账户直接发布，无需再走「提交 → 审核」
    review_status = "APPROVED" if kind == "PUBLIC" else "NONE"

    with transaction.atomic():
        cd = pack["course"]
        course, created = Course.objects.update_or_create(
            org=org,
            code=cd["code"],
            created_by_id=owner_id,
            defaults={
                "major": major,
                "name": cd["name"],
                "grade_band": cd.get("grade_band") or "SECONDARY_VOCATIONAL",
                "level": cd.get("level") or "SECONDARY",
                "textbook": cd.get("textbook") or {},
                "style_config": cd.get("style_config") or {},
                "kind": kind,
                "review_status": review_status,
                "status": "ACTIVE",
            },
        )
        stats["course"] += 1
        stats["created" if created else "skipped"]["course"] += 1

        node_by_name: dict[str, KnowledgeNode] = {}
        for ch_d in pack["chapters"]:
            chapter, created = Chapter.objects.update_or_create(
                course=course,
                seq=int(ch_d["seq"]),
                defaults={
                    "org": org,
                    "name": ch_d["name"],
                    "code": ch_d["code"],
                    "subject": course.code,
                    "grade_band": course.grade_band,
                    "part_seq": ch_d.get("part_seq"),
                    "part_name": ch_d.get("part_name") or "",
                    "created_by_id": owner_id,
                    "kind": kind,
                    "status": "ACTIVE",
                },
            )
            stats["chapter"] += 1
            stats["created" if created else "skipped"]["chapter"] += 1

            for t_d in ch_d.get("tasks") or []:
                task, created = Task.objects.update_or_create(
                    course=course,
                    chapter=chapter,
                    seq=int(t_d["seq"]),
                    defaults={
                        "org": org,
                        "name": t_d["name"],
                        "code": t_d["code"],
                        "created_by_id": owner_id,
                        "kind": kind,
                        "status": "ACTIVE",
                    },
                )
                stats["task"] += 1
                stats["created" if created else "skipped"]["task"] += 1

                for k_d in t_d.get("knowledge") or []:
                    node, created = KnowledgeNode.objects.update_or_create(
                        org=org,
                        code=k_d["code"],
                        created_by_id=owner_id,
                        defaults={
                            "course": course,
                            "task": task,
                            "subject": course.code,
                            "grade_band": course.grade_band,
                            "name": k_d["name"],
                            "seq_in_task": k_d.get("seq"),
                            "sort_order": k_d.get("seq") or 0,
                            "exam_weight": k_d.get("exam_weight", 1.0),
                            "level": 4,
                            "kind": kind,
                            "status": "ACTIVE",
                        },
                    )
                    node_by_name[node.name] = node
                    stats["node"] += 1
                    stats["created" if created else "skipped"]["node"] += 1

                    TaskKnowledge.objects.update_or_create(
                        task=task,
                        knowledge_node=node,
                        defaults={
                            "org": org,
                            "seq_in_task": k_d.get("seq"),
                            "is_primary": True,
                        },
                    )

                    items = k_d.get("entry_items")
                    if not items:
                        _, items = _normalize_entries(k_d.get("entries") or [])

                    for ei, item in enumerate(items, 1):
                        title = item.get("title") or f"{k_d['name']}#{ei}"
                        content = item["content"]
                        existing = KnowledgeEntry.objects.filter(
                            org=org,
                            course=course,
                            entry_links__node=node,
                            title=title,
                            deleted_at__isnull=True,
                        ).first()
                        if existing is None:
                            entry = KnowledgeEntry.objects.create(
                                org=org,
                                course=course,
                                chapter=chapter,
                                title=title,
                                content=content,
                                entry_type=item.get("entry_type") or "CONCEPT",
                                source_type="TEACHER_INPUT",
                                source_ref=item.get("source_ref") or f"课程包/{k_d['code']}",
                                status="ACTIVE",
                                visibility="ORG",
                                created_by_id=owner_id,
                            )
                            KnowledgeEntryNode.objects.update_or_create(
                                entry=entry,
                                node=node,
                                defaults={"org": org, "weight": 1.0, "source": "TEACHER"},
                            )
                            KnowledgeEntryService.snapshot_version(
                                entry, change_note="初始建库导入", operator_id=owner_id,
                            )
                            stats["version"] += 1
                            stats["created"]["entry"] += 1
                            stats["created"]["version"] += 1
                        else:
                            changed = (
                                existing.content != content
                                or existing.entry_type != (item.get("entry_type") or "CONCEPT")
                            )
                            existing.chapter = chapter
                            existing.content = content
                            existing.entry_type = item.get("entry_type") or "CONCEPT"
                            if item.get("source_ref"):
                                existing.source_ref = item["source_ref"]
                            existing.status = "ACTIVE"
                            existing.save()
                            if changed or existing.current_version_no == 0:
                                KnowledgeEntryService.snapshot_version(
                                    existing, change_note="课程包更新", operator_id=owner_id,
                                )
                                stats["version"] += 1
                                stats["created"]["version"] += 1
                            else:
                                stats["skipped"]["version"] += 1
                            stats["skipped"]["entry"] += 1
                        stats["entry"] += 1

        # 写入图谱边
        if sync_edges:
            for e in pack.get("edges") or []:
                src = node_by_name.get(e["from"])
                dst = node_by_name.get(e["to"])
                rel = e.get("relation") or "PREREQUISITE"
                if src is None or dst is None or src.id == dst.id:
                    stats["edge_skipped"] += 1
                    stats["skipped"]["edge"] += 1
                    continue
                if rel == "PREREQUISITE":
                    existed = KnowledgeEdge.objects.filter(
                        org=org, from_node=src, to_node=dst, relation="PREREQUISITE",
                    ).exists()
                    try:
                        KnowledgeTreeService.add_prerequisite(
                            org_id=org.id, node_id=dst.id, prerequisite_id=src.id,
                        )
                        stats["edge_ok"] += 1
                        stats["created" if not existed else "skipped"]["edge"] += 1
                    except Exception as exc:  # noqa: BLE001 — 成环等业务拒绝，跳过并记录
                        stats["warnings"].append(
                            f"跳过成环前置边 {e['from']} -> {e['to']}: {exc}"
                        )
                        stats["edge_skipped"] += 1
                        stats["skipped"]["edge"] += 1
                elif rel == "RELATED":
                    _, created = KnowledgeEdge.objects.update_or_create(
                        from_node=src,
                        to_node=dst,
                        relation="RELATED",
                        defaults={"org": org, "weight": 1.0},
                    )
                    stats["edge_ok"] += 1
                    stats["created" if created else "skipped"]["edge"] += 1
                else:
                    stats["edge_skipped"] += 1
                    stats["skipped"]["edge"] += 1

    stats["course_id"] = course.id
    return stats
