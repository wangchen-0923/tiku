"""`IngestBatch.file_keys` 的**唯一**读写入口（卷 / 答案两种角色）。

## 为什么必须有一个模块管它

`file_keys` 原本是「裸 asset id 数组」，全项目有 6 处直接 `int(keys[0])`
（`pages.ensure_page_asset` / `pages.crop_figure` / 验收脚本 / 导出脚本）。
一旦写入结构换成带角色的字典，那些 `int()` 会在**运行时报 TypeError**：
框选页图渲染不出来、配图裁剪失败 —— 而报错位置离「上传答案文件」很远。

所以结构变更必须配一个双读层：**写侧只写新结构，读侧两种都认**。

## 新结构

    [{"asset_id": 123, "role": "PAPER"},
     {"asset_id": 456, "role": "PAPER_PDF"},     ← Word 才有
     {"asset_id": 789, "role": "ANSWER"}]

· `PAPER`：试卷/题目源文件。一个批次只有一份，**恒排第一** ——
  下载原件、审计取它。
· `PAPER_PDF`：**Word 导入时由源文件转换出来的 PDF**（2026-11-16）。
  渲染页图与按 300dpi 重裁配图取它，而不是原 `.docx` ——
  PyMuPDF 虽然能直接渲染 docx，但会**丢掉全部内嵌图片**，
  页图上「第 12 题下面四个选项图」会整块消失且不报错。
· `ANSWER`：参考答案文件。可选，最多一份（补传是替换语义，见 5.2）。

## 旧结构

    [123]   ← 裸 id 数组

读侧一律按「裸 id = `PAPER`」解释。这是**旧数据的事实**，不是猜测：
那时候只有源文件一个概念，写进去的必然是试卷。

★ 不做「按扩展名猜角色」：答案册和试卷都可能是 `.docx`，
  猜错的表现是「页图渲染出答案册的第一页」，而界面不会报任何错。
"""

from __future__ import annotations

from typing import Any

#: 文件角色。
ROLE_PAPER = "PAPER"
ROLE_ANSWER = "ANSWER"
#: ★ 2026-11-16：Word 导入时由源文件**转换**出来的 PDF（渲染件）。
#:
#:   为什么要单独存一份而不是每次现转：页图渲染（`pages.ensure_page_asset`）
#:   是**按需**的，老师第一次打开框选页就会触发一次渲染 —— 如果那时才转 Word，
#:   一个同步 HTTP 请求要干等 20 秒（Word 冷启动更久）。切题阶段已经转过一次，
#:   把产物留下来，页图渲染就退化成「读一个 PDF、渲染一页」。
#:
#:   ★ 它**不是**源文件：删源文件时它跟着删（同寿），
#:     但取「源文件」的地方（下载原件、审计）必须仍然拿到原始 .docx。
ROLE_PAPER_PDF = "PAPER_PDF"

_VALID_ROLES = (ROLE_PAPER, ROLE_ANSWER, ROLE_PAPER_PDF)

#: 排序：源文件恒第一（`pages` 与导出取「第一份」），答案是附属，渲染件居中。
_ROLE_ORDER = {ROLE_PAPER: 0, ROLE_PAPER_PDF: 1, ROLE_ANSWER: 2}


def _asset_id_of(raw: Any) -> int | None:
    """从一条记录里取 asset id。裸 id（旧结构）与字典（新结构）都认。"""
    if isinstance(raw, dict):
        raw = raw.get("asset_id")
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _role_of(raw: Any) -> str:
    """一条记录的角色。裸 id → `PAPER`（旧结构只有源文件）。"""
    if isinstance(raw, dict):
        role = str(raw.get("role") or "").strip().upper()
        if role in _VALID_ROLES:
            return role
        # ★ 认不出的角色**不许**默认成 PAPER：那会让答案册被当成源文件去渲染页图。
        #   这里返回空串，由调用方决定（读侧跳过并让上层报错）。
        return ""
    return ROLE_PAPER


def ids_of(file_keys: Any, role: str) -> list[int]:
    """按角色取 asset id（保持原顺序，去重）。"""
    out: list[int] = []
    for raw in file_keys or []:
        if _role_of(raw) != role:
            continue
        aid = _asset_id_of(raw)
        if aid and aid not in out:
            out.append(aid)
    return out


def paper_asset_ids(file_keys: Any) -> list[int]:
    """试卷源文件（旧数据的裸 id 也在这里）。"""
    return ids_of(file_keys, ROLE_PAPER)


def answer_asset_ids(file_keys: Any) -> list[int]:
    """答案文件。旧数据恒为空 —— 那时没有这个概念。"""
    return ids_of(file_keys, ROLE_ANSWER)


def render_asset_ids(file_keys: Any) -> list[int]:
    """Word 转换出的 PDF（渲染件）。没有转换时为空 —— 那是常态，不是错误。

    ★ 读侧必须**先问这里、再问 `paper_asset_ids`**：
      存量 Word 批次没有这一条，拿原 .docx 去按 PDF 渲染虽然
      能出页（PyMuPDF 的 Office 支持），但**内嵌图片会全部丢失**，
      页图看上去"少了半页内容"。见 `pages.ensure_page_asset` 的说明。
    """
    return ids_of(file_keys, ROLE_PAPER_PDF)


def first_paper_asset_id(file_keys: Any) -> int | None:
    ids = paper_asset_ids(file_keys)
    return ids[0] if ids else None


def first_answer_asset_id(file_keys: Any) -> int | None:
    ids = answer_asset_ids(file_keys)
    return ids[0] if ids else None


def all_asset_ids(file_keys: Any) -> list[int]:
    """**不分角色**取全部 asset id（清理 / 孤儿检查用）。

    ★ 刻意不复用 `ids_of()`：它按角色过滤，而认不出的角色会被跳过。
      清理场景恰恰要把「角色写坏了」的那几条也带上 —— 漏一个就是
      盘上永久的孤儿（库里有行、没有引用、谁也不会再删它）。
    """
    out: list[int] = []
    for raw in file_keys or []:
        aid = _asset_id_of(raw)
        if aid and aid not in out:
            out.append(aid)
    return out


def normalize(file_keys: Any) -> list[dict[str, Any]]:
    """旧结构 → 新结构（幂等）。写入前用它统一形状。"""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for raw in file_keys or []:
        role = _role_of(raw)
        aid = _asset_id_of(raw)
        if not aid or not role:
            continue
        key = (role, aid)
        if key in seen:
            continue
        seen.add(key)
        out.append({"asset_id": aid, "role": role})
    return out


def append(file_keys: Any, asset_id: int | None, role: str) -> list[dict[str, Any]]:
    """追加一条，返回**新结构**列表（不改入参）。

    ★ 同一角色**替换**而不是追加：答案文件是整份替换的语义
      （见提示词包 5.2），留着旧 asset 会造成「两份答案都在 file_keys 里，
      但只有一份被匹配用」—— 而界面上完全看不出来。
      ★ 试卷角色也走替换：一个批次一份源文件，多份是无意义状态。
    """
    if asset_id is None:
        return normalize(file_keys)
    role = str(role or "").strip().upper()
    if role not in _VALID_ROLES:
        raise ValueError(f"未知的文件角色 {role!r}（只支持 {_VALID_ROLES}）")
    kept = [x for x in normalize(file_keys) if x["role"] != role]
    kept.append({"asset_id": int(asset_id), "role": role})
    # ★ 顺序稳定：PAPER 在前。渲染页图/裁剪配图取「第一份试卷」，
    #   顺序飘了就会出现「同样代码今天取到答案册」。排序键显式写死。
    kept.sort(key=lambda x: (_ROLE_ORDER.get(x["role"], 9), x["asset_id"]))
    return kept


def file_count(file_keys: Any, role: str) -> int:
    """该角色有几份文件。

    ★ 只做计数，**不做「取第几份」**：源文件/答案文件各只允许一份，
      多份是无意义状态（由 `append()` 的替换语义保证），
      这里留着只为断言「确实只有一份」。
    """
    return len(ids_of(file_keys, role))
