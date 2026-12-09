"""教材 → 归一化「纯文字版」docx + 清单（P1）。

    python scripts/kb_normalize_textbook.py --course JXJC \
      --src "G:/桌面/数控加工机械基础（可编辑版）.docx" \
      --offsets tmp/jx_offset.tsv --page-starts tmp/jx_page_starts.tsv \
      --out-docx tmp/机械基础-归一版.docx --manifest tmp/机械基础-归一清单.json

为什么要有这一步（P1）：

  原版 docx 的标题层级是脏的——H4 里混着填空题干（`2.公称尺寸是（）尺寸。`），
  H2 里混着 `温度` / `中国航天` / `非`，零件测量还有 `凹任务小结`。
  `split_document()` 是按 `#` 前缀切块的，脏标题会被原样写进 `heading_path`。
  所以先在**资料侧**归一（H1 项目 / H2 任务 / H3 活动|一、二、三），
  不动后端切块逻辑——改切块逻辑会影响所有已有资料，改资料只影响这两册。

归一规则（全部可判定，命中即执行）：

  1. `项目X…` → H1；`任务X…` → H2；`活动X…` / `一、` / `二、` / `任务小结` /
     `任务实施` / `知识拓展` / `附录N` → H3；其余 → 正文。
  2. 首个 `项目X` 之前的一切（封面、版权、前言、目录）丢弃。
  3. `想一想` / `思考与练习` / `任务评价` / `参考文献` 整节丢弃（练习与评价表
     不是教学依据；留着会被当成原文块依据，把同义练习句当成卡片出处）。
  4. 纯数字行（页眉页脚的 `011121314`）、纯标点行丢弃。
  5. 已知 OCR 噪声前缀（`凹` `回` `。` `口`）在紧跟 `任务…`/`活动…` 时剥掉。
  6. 表格按行展开成 `A | B | C`（与 `extract._docx_table_rows` 同格式），图片不进块。
  7. 零件测量缺 `任务一/任务三…` 标题（整个项目只有 `活动X`）——按 `--task-plan`
     给的锚点（每个任务第一条活动标题）补 `任务X <库内任务名>` 合成标题，
     清单里标 `synthetic=true`；锚点必须命中且只命中一次，否则报错退出。

页码：`--offsets` / `--page-starts` 由 Word COM 导出（`scripts/export_docx_pages.ps1`），
  逐段 `Range.Start` → 页起始偏移二分得 **Word 页序**；`--page-offset` 换算成印刷页码。
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

PROJECT_RE = re.compile(r"^项目[一二三四五六七八九十]")
TASK_RE = re.compile(r"^任务[一二三四五六七八九十]")
ACT_RE = re.compile(r"^活动[一二三四五六七八九十]")
SECT_RE = re.compile(r"^[一二三四五六七八九十]{1,3}[、．.]")
MISC_RE = re.compile(r"^(任务目标|任务小结|知识拓展|知识链接|任务实施|检测报告|附录\s*\d+)")
SKIP_SECTION_RE = re.compile(r"(想一想|思考与练习|任务评价|主要参考文献|^参考文献)")
NOISE_PREFIX = "凹回口。，,"
DROP_PUNCT = re.compile(r"^[\s。，、；：？！·—\-…\.\,\;\:\?\!\|]+$")
PAGE_NO_RE = re.compile(r"^[\d\s]{2,}$")
#: 目录行：标题后跟「／007」「……007」「. 007」这类页码。目录必须先剔，
#: 否则 `项目一…` 会在目录处就 started=True，后面所有段的页匹配全被目录行带偏。
TOC_RE = re.compile(r"[／/…·\.]\s*\d{1,3}$")
#: 续行合并的例外：编号项 / 表格行 / 图注不从上一段续接。
CONTINUE_BREAK_RE = re.compile(
    r"^([0-9]{1,2}[.．、]|[(（][0-9一二三四五六七八九十]{1,2}[)）]|[①-⑩]|表\s*\d|图\s*\d|注[:：])"
)
WS = re.compile(r"[\s\u00a0\u3000]+")


def norm_ws(s: str) -> str:
    return WS.sub(" ", (s or "").strip())


def iter_body(doc):
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield Table(child, doc)


def clean_heading(text: str) -> str:
    t = text.strip()
    while t and t[0] in NOISE_PREFIX:
        rest = t[1:].lstrip()
        if PROJECT_RE.match(rest) or TASK_RE.match(rest) or ACT_RE.match(rest):
            t = rest
        else:
            break
    return t


def classify(text: str) -> tuple[int, str]:
    if PROJECT_RE.match(text):
        return 1, "project"
    if TASK_RE.match(text):
        return 2, "task"
    if ACT_RE.match(text) or SECT_RE.match(text) or MISC_RE.match(text):
        return 3, "section"
    return 0, "body"


def load_offsets(path: Path):
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            start, _, text = line.partition("\t")
            rows.append((int(start), norm_ws(text)))
    return rows


def load_page_starts(path: Path):
    starts = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            _, _, val = line.partition("\t")
            starts.append(int(val))
    starts.sort()
    return starts


def table_rows(table: Table) -> list[str]:
    rows: list[str] = []
    for row in table.rows:
        cells: list[str] = []
        for cell in row.cells:
            v = norm_ws((cell.text or "").replace("\n", " "))
            if cells and cells[-1] == v:
                continue
            cells.append(v)
        line = " | ".join(c for c in cells if c)
        if line:
            rows.append(line)
    return rows


def build(args) -> dict:
    doc = Document(args.src)
    offsets = load_offsets(Path(args.offsets))
    page_starts = load_page_starts(Path(args.page_starts))
    ptr = 0

    def page_of_start(start: int) -> int:
        return bisect.bisect_right(page_starts, start) if page_starts else 0

    plan = []
    if args.task_plan:
        plan = json.loads(Path(args.task_plan).read_text(encoding="utf-8"))
    plan_hit = {p["anchor"]: 0 for p in plan}
    plan_done = set()

    items: list[dict] = []
    skipped: list[dict] = []
    started = False
    skipping = False

    def match_page(raw: str) -> int:
        nonlocal ptr
        key = norm_ws(raw)[:50]
        j = ptr
        while j < len(offsets):
            cand = offsets[j][1]
            if cand.startswith(key) or (key and key.startswith(cand[:50])):
                break
            j += 1
        if j < len(offsets):
            ptr = j + 1
            return page_of_start(offsets[j][0])
        if offsets:
            return page_of_start(offsets[min(ptr, len(offsets) - 1)][0])
        return 0

    def push(level: int, text: str, page: int, synthetic: bool = False,
             kind: str = "") -> None:
        # ★ 这两本"可编辑版"是 PDF→Word 转换来的：**一行一个段落**，
        #   一句话被切成好几段（`离合器应当接合迅` / `速、分离彻底…`）。
        #   不合并的话，卡片里任何跨行的词（"迅速"）都不存在于资料文本，
        #   回挂会把整批卡判成"原文里没有"——实测 READY 只有 34%。
        #   判据：上一段是正文且**不以终止标点结尾**，且当前段不是编号/表格行
        #   → 视为同一自然段的续行，直接续上。
        if (level == 0 and kind != "table" and items
                and items[-1]["level"] == 0 and items[-1]["kind"] != "table"
                and items[-1]["text"]
                and items[-1]["text"][-1] not in "。！？；：…”）】》"
                and not CONTINUE_BREAK_RE.match(text)):
            items[-1]["text"] += text
            return
        items.append({
            "i": len(items), "level": level, "text": text,
            "page": page, "synthetic": synthetic, "kind": kind,
        })

    for item in iter_body(doc):
        if isinstance(item, Table):
            if not started or skipping:
                continue
            page = page_of_start(offsets[min(ptr, len(offsets) - 1)][0]) if offsets else 0
            for row in table_rows(item):
                if DROP_PUNCT.match(row) or PAGE_NO_RE.match(row):
                    continue
                push(0, row, page, kind="table")
            continue

        raw = (item.text or "").strip()
        if not raw:
            continue
        text = norm_ws(clean_heading(raw))
        if not text:
            continue
        if PAGE_NO_RE.match(text) or DROP_PUNCT.match(text):
            skipped.append({"text": raw[:60], "reason": "页码/纯标点"})
            continue
        if TOC_RE.search(text) and len(text) <= 80:
            skipped.append({"text": text[:60], "reason": "目录行"})
            continue

        level, kind = classify(text)

        if not started:
            if level == 1:
                started = True
            else:
                skipped.append({"text": text[:60], "reason": "封面/版权/前言/目录"})
                continue

        if SKIP_SECTION_RE.search(text):
            skipping = True
            skipped.append({"text": text[:60], "reason": "练习/评价/参考文献整节"})
            continue
        if skipping:
            # ★ 跳过区必须有**确定的出口**。原先只认 H1/H2/H3，但这两本书的
            #   小节标题大量是 `3.离合器` 这种 H4/正文级（样式没升到大纲级别），
            #   于是一次「想一想」会把整章剩下的正文全部吃掉（实测漏掉
            #   离合器整节，回挂覆盖率被压到 34%）。
            #   出口判据：命中大纲级标题，或「短行 + 不以句读结尾」的类标题行。
            heading_like = (
                len(text) <= 30 and text[-1] not in "。！？；：，、"
            )
            if level in (1, 2, 3) or heading_like:
                skipping = False
            else:
                skipped.append({"text": text[:60], "reason": "练习/评价/参考文献整节"})
                continue

        page = match_page(raw)

        # 合成任务标题：锚点命中即先插一条 H2
        # ★ 只在**标题行**上匹配锚点：正文里也会出现「用游标卡尺测量轴径」
        #   这类短语，若不限层级就会在正文中间凭空插一条任务标题。
        for p in (plan if level in (2, 3) else []):
            if p["anchor"] in text:
                plan_hit[p["anchor"]] += 1
                if p["code"] not in plan_done:
                    plan_done.add(p["code"])
                    if level != 2 or not text.startswith(f"任务{p['cn']}"):
                        push(2, f"任务{p['cn']} {p['name']}", page, synthetic=True, kind="task")
                break

        push(level, text, page, kind=kind)

    missing = [p["code"] for p in plan if p["code"] not in plan_done]
    if missing:
        raise SystemExit(f"锚点未命中：{missing}；命中计数 {plan_hit}")
    dup = {k: v for k, v in plan_hit.items() if v > 1}
    if dup:
        raise SystemExit(f"锚点重复命中（会插两次任务标题）：{dup}")

    out = Document()
    style_map = {0: None, 1: "Heading 1", 2: "Heading 2", 3: "Heading 3"}
    for it in items:
        p = out.add_paragraph(it["text"])
        if style_map[it["level"]]:
            p.style = out.styles[style_map[it["level"]]]
    Path(args.out_docx).parent.mkdir(parents=True, exist_ok=True)
    out.save(args.out_docx)

    manifest = {
        "source": str(args.src),
        "course": args.course,
        "docx": str(args.out_docx),
        "page_offset": args.page_offset,
        "items": items,
        "skipped": skipped,
        "counts": {
            "items": len(items),
            "h1": sum(1 for i in items if i["level"] == 1),
            "h2": sum(1 for i in items if i["level"] == 2),
            "h3": sum(1 for i in items if i["level"] == 3),
            "body": sum(1 for i in items if i["level"] == 0),
            "synthetic": sum(1 for i in items if i["synthetic"]),
            "skipped": len(skipped),
        },
        "calibration": [
            {"text": i["text"][:44], "page": i["page"]}
            for i in items if i["level"] == 2
        ],
    }
    Path(args.manifest).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8",
    )
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--course", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--offsets", required=True)
    ap.add_argument("--page-starts", required=True)
    ap.add_argument("--out-docx", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--task-plan", default="")
    ap.add_argument("--page-offset", type=int, default=0)
    args = ap.parse_args()
    m = build(args)
    print(json.dumps(m["counts"], ensure_ascii=False))
    for c in m["calibration"]:
        print(f"  H2 p{c['page']:>3}  {c['text']}")


if __name__ == "__main__":
    main()
