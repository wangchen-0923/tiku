"""标题 → 知识点匹配（确定性，不调模型）。

## 为什么需要它

真实反馈：一份 14 块的资料，老师只挂了 1 个知识点，结果 **只有前 2 条候选
带知识点，其余 12 条全空**。而原文块的 `heading_path` 明明写着
「任务一　认识互换性 / 一、标准与标准化」——对应的知识点就叫
「标准的概念」「标准化的概念」。

问题不在模型「不聪明」，在**入口没给范围**：
`parse_document` 只在 `node_hints`（老师挂的 1 个点）里挑，
其余块无论标题多清楚都无选项。

## 分工

    · 标题/小节名 → 知识点：**确定性匹配**（本模块）。可复现、零成本，
      错了能一眼看出来（标题和知识点名就摆在那里）。
    · 正文内容 → 这段该拆几条、怎么表述：**模型**。

## 两段式匹配（第一版直接按名字比，精度不够，这是第二版）

    第 1 段  标题 → 任务：`任务一　认识互换性` → 任务「认识互换性」
    第 2 段  任务内 → 知识点：按小节名与知识点名的最长公共子串打分

★ 必须先定任务再比名字。否则「尺寸公差」这四个字会把
  「传动轴的尺寸公差检测项目」（另一章的综合检测）也拉成强匹配——
  它在语义上完全无关，但字符串上是真包含。

## 分数口径

- `EXACT`  小节名与知识点名完全一致
- `STRONG` 最长公共子串覆盖较短一方的 60% 以上（「标准与标准化」→「标准化的概念」）
- `TASK`   只命中任务名 —— 同任务的点都算候选，但**不自动挂接**
- `WEAK`   正文二元组重合（只在没有任务可归时兜底，不给自动挂接）

只有 `EXACT` / `STRONG` 允许自动补挂；补挂的候选必须带
`node_match_source=HEADING`，让老师知道这条不是模型判断的。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

#: 任务前缀（「任务一」「任务 3」）——比较任务名前先剥掉。
_TASK_PREFIX_RE = re.compile(r"^任务\s*[0-9一二三四五六七八九十]+\s*")

#: 序号前缀（「一、」「1.」「（三）」）。
_NUM_PREFIX_RE = re.compile(
    r"^[（(]?\s*(?:[0-9]+|[一二三四五六七八九十]+)\s*[)）.、,，:：]\s*"
)

#: 归一化要删掉的符号（保留中英文与数字）。
_PUNCT_RE = re.compile(
    r"[\s\-—_·、,，。.;；:：!！?？\"'“”‘’()（）\[\]【】《》<>/\\|]+"
)

#: 低于这个分不算候选。
MIN_SCORE = 45

#: 允许自动补挂的最低分（EXACT / STRONG）。
AUTO_FILL_SCORE = 85

#: 同任务节点的基础分：让它们成为候选，但不算强匹配。
TASK_FLOOR_SCORE = 55

#: 命中任务时的加分 / 未命中任务时的减分。
#: ★ 一加一减解决「传动轴的尺寸公差检测项目」：它的名字里确实有「尺寸公差」，
#:   但它属于另一章的综合检测任务——加分给同任务、减分压跨任务。
TASK_BONUS = 20
CROSS_TASK_PENALTY = 30

#: 正文重合度能提供的**排序**加分上限（不改变 EXACT/STRONG/TASK 标签）。
TEXT_BONUS_MAX = 20

#: 单块最多给模型几个候选。
DEFAULT_LIMIT = 6

#: 短于这个长度的公共子串不算信号（「配合」「尺寸」这类太泛）。
MIN_LCS = 3

#: 连接词：算公共子串前删掉。
#: ★ 「标准与标准化」与「标准化与互换性的关系」共享「标准化与」，
#:   不删连接词会把两个不同的知识点算成高度相似。
_CONNECTIVE_RE = re.compile(r"[与和及或之的]")


def normalize_text(value: Any) -> str:
    """去掉编号、空白与标点，只留中英文数字。

    ★ 不做同义词替换：「公差」与「尺寸公差」是两个知识点，
      合并会把内容挂到更宽的节点上，而那种错误入库后极难发现。
    """
    text = str(value or "").strip().replace("\u3000", " ")
    text = _TASK_PREFIX_RE.sub("", text)
    text = _NUM_PREFIX_RE.sub("", text)
    return _PUNCT_RE.sub("", text)


def heading_segments(heading_path: str) -> list[str]:
    """`A / B / C` → `[A, B, C]`。

    ★ 只按 `" / "` 切：这是 `extract.py` 生成标题路径时的分隔符，
      教材标题里本身的 `/`（如「孔/轴」）不该被当层级。
    """
    return [s.strip() for s in str(heading_path or "").split(" / ") if s.strip()]


def _lcs_len(a: str, b: str) -> int:
    """最长公共子串长度（不要求连续以外的任何语义）。

    ★ 不用「最长公共子序列」：子序列会把「标准」和「标准化」里
      跳跃的字符也算上，导致「标准差」这类无关词被算高。
    """
    if not a or not b:
        return 0
    if len(a) > len(b):
        a, b = b, a
    best = 0
    prev = [0] * (len(a) + 1)
    for ch in b:
        cur = [0] * (len(a) + 1)
        for i, ca in enumerate(a, 1):
            if ca == ch:
                cur[i] = prev[i - 1] + 1
                if cur[i] > best:
                    best = cur[i]
        prev = cur
    return best


def _core(value: str) -> str:
    """归一化后再删连接词，只留实词骨架。"""
    return _CONNECTIVE_RE.sub("", normalize_text(value))


def _name_score(segments: list[str], node_name: str) -> tuple[int, bool]:
    """小节名与知识点名的匹配分 → `(score, prefix_hit)`。

    口径（保守优先，宁可少给也不乱挂）：
        100  小节名与知识点名完全一致
         92  小节名完整包含知识点名（名长 ≥ 4，避免「公差」这种两字词）
         85  最长公共子串 ≥ 4 且覆盖较短一方一半以上
         75  最长公共子串 ≥ 3 且覆盖较短一方六成以上

    `prefix_hit` = 命中的公共子串正好是知识点名的**开头**
    （「标准与标准化」→「标准化的概念」）。这种情形即使分数只有 75，
    也允许自动补挂：小节名就是从这个词展开的。
    """
    name = _core(node_name)
    if not name:
        return 0, False
    best = 0
    prefix = False
    for raw in segments:
        seg = _core(raw)
        if not seg:
            continue
        if seg == name:
            return 100, True
        if len(name) >= 4 and name in seg:
            best = max(best, 92)
            prefix = True
            continue
        if len(seg) >= 4 and seg in name:
            # 整段小节名就是知识点名的一部分（「尺寸公差」→「尺寸公差及其计算」）。
            # ★ 要求小节名 ≥ 4 字：「互换性」这种通用词会把
            #   「标准化与互换性的关系」也算成强匹配，那是任务归属不是小节主题。
            best = max(best, 85)
            prefix = True
            continue
        lcs = _lcs_len(seg, name)
        if lcs < MIN_LCS:
            continue
        ratio = lcs / min(len(seg), len(name))
        if lcs >= 4 and ratio >= 0.5:
            best = max(best, 85)
        elif ratio >= 0.6:
            best = max(best, 75)
        # 命中的公共子串落在知识点名开头（「标准与标准化」→「标准化的概念」）：
        # 名字的前 lcs 个字在标题里出现过，就认为是从这个词展开的小节。
        if name[:lcs] and name[:lcs] in seg:
            prefix = True
    return best, prefix


def _task_score(segments: list[str], task_name: str) -> int:
    """标题是否指向这个任务（0–100）。`任务一　认识互换性` → 100。"""
    task = normalize_text(task_name)
    if not task:
        return 0
    best = 0
    for raw in segments:
        seg = normalize_text(raw)
        if not seg:
            continue
        if seg == task:
            return 100
        if task in seg:
            best = max(best, 95)
            continue
        lcs = _lcs_len(seg, task)
        if lcs >= max(MIN_LCS, int(len(task) * 0.6)):
            best = max(best, 80)
    return best


def _text_ratio(name: str, text: str) -> float:
    """`name` 的字符二元组在正文里出现的比例（0–1）。"""
    if len(name) < 2 or not text:
        return 0.0
    grams = {name[i:i + 2] for i in range(len(name) - 1)}
    if not grams:
        return 0.0
    return sum(1 for g in grams if g in text) / len(grams)


def match_label(score: int) -> str:
    if score >= 100:
        return "EXACT"
    if score >= AUTO_FILL_SCORE:
        return "STRONG"
    if score >= TASK_FLOOR_SCORE:
        return "TASK"
    return "WEAK"


def _matched_tasks(
    segments: list[str],
    nodes: list[dict[str, Any]],
    leaf_scores: dict[int, int],
    text: str = "",
) -> set[Any]:
    """本块标题（或正文）指向哪些任务。

    三条路依次收紧：
      ① 标题里写着任务名（`任务一　认识互换性` → 任务「认识互换性」）；
      ② 标题没写任务名、但某个任务里有节点的名字对得上
         （「任务三　认识基准制与配合」vs 任务名「认识配合与配合制」——
          字面对不上，但该任务下的「ISO 配合制与两种基准制」对得上）；
      ③ 标题完全对不上时，看正文最像哪个任务的节点
         （「二、配合类型」标题太泛，但正文在讲间隙/过盈/过渡配合）。
    """
    hit: set[Any] = set()
    task_names: dict[Any, str] = {}
    best_in_task: dict[Any, int] = {}
    for node in nodes:
        tid = node.get("task_id")
        if tid is None:
            continue
        task_names.setdefault(tid, str(node.get("task_name") or ""))
        best_in_task[tid] = max(
            best_in_task.get(tid, 0), leaf_scores.get(int(node["node_id"]), 0)
        )

    for tid, name in task_names.items():
        if _task_score(segments, name) >= 80:
            hit.add(tid)
    if hit:
        return hit

    strong_tasks = {tid for tid, sc in best_in_task.items() if sc >= 75}
    if strong_tasks:
        return strong_tasks

    if text:
        norm_text = normalize_text(text[:400])
        text_by_task: dict[Any, float] = {}
        for node in nodes:
            tid = node.get("task_id")
            if tid is None:
                continue
            ratio = _text_ratio(_core(str(node.get("node_name") or "")), norm_text)
            text_by_task[tid] = max(text_by_task.get(tid, 0.0), ratio)
        top = max(text_by_task.values(), default=0.0)
        if top >= 0.6:
            # 并列取「差不多像」的任务（0.1 以内），不硬挑一个
            hit = {tid for tid, r in text_by_task.items() if r >= top - 0.1}
    return hit


def match_block_nodes(
    *,
    heading_path: str,
    text: str,
    pool: Iterable[dict[str, Any]],
    limit: int = DEFAULT_LIMIT,
    min_score: int = MIN_SCORE,
) -> list[dict[str, Any]]:
    """给一块内容挑候选知识点（按分数降序）。

    `pool` 元素：`{node_id, node_code, node_name, task_id, task_name}`。
    返回：`{node_id, node_code, node_name, score, match}`。

    算法（顺序固定）：
      ① 每个知识点按**标题**打分（`_name_score`）；
      ② 标题打不动时，用正文的字符二元组兜底（只到 WEAK）；
      ③ 认定本块属于哪个任务：同任务 +20 且不低于基础分，
         跨任务 −30 —— 这一步把「名字像但属于别的任务」的节点按住。
    """
    segments = heading_segments(heading_path)
    nodes = list(pool)
    if not nodes:
        return []

    # ★ 只拿「小节名」参与名字匹配，**排除任务名那一段**。
    #   「任务三　认识基准制与配合」里的「制配合」会把「基孔制配合」
    #   算成与本节高度相关——那是任务归属，不是这一小节在讲的东西。
    #   任务归属已经由 `_matched_tasks` 用加分/减分处理。
    name_segments = [
        s for s in segments
        if not _TASK_PREFIX_RE.match(s.replace("\u3000", " ").strip())
    ]
    if not name_segments:
        # 整条 heading 只有任务名（「任务二　认识尺寸公差」）：
        # 这时任务名就是唯一可用信息，照常参与打分。
        name_segments = segments[-1:]

    leaf_scores: dict[int, int] = {}
    for n in nodes:
        nid = int(n["node_id"])
        sc, _pf = _name_score(name_segments, str(n.get("node_name") or ""))
        leaf_scores[nid] = sc
    # ★ 自动补挂只认**最末一段**（最具体的小节名）的证据。
    leaf_only = name_segments[-1:]
    leaf_evidence: dict[int, tuple[int, bool]] = {
        int(n["node_id"]): _name_score(leaf_only, str(n.get("node_name") or ""))
        for n in nodes
    }
    hit_tasks = _matched_tasks(segments, nodes, leaf_scores, text or "")
    norm_text = normalize_text(text[:400]) if text else ""

    scored: list[dict[str, Any]] = []
    for node in nodes:
        nid = int(node["node_id"])
        name = str(node.get("node_name") or "")
        score = leaf_scores.get(nid, 0)
        ratio = _text_ratio(_core(name), norm_text) if norm_text else 0.0

        if score < TASK_FLOOR_SCORE:
            if ratio >= 0.6:
                score = max(score, 52)
            elif ratio >= 0.4:
                score = max(score, 46)

        if hit_tasks:
            if node.get("task_id") in hit_tasks:
                score = max(score + TASK_BONUS, TASK_FLOOR_SCORE)
            else:
                score -= CROSS_TASK_PENALTY

        if score < min_score:
            continue
        final = max(0, min(100, score))
        leaf_score, leaf_prefix = leaf_evidence.get(nid, (0, False))
        task_matched = bool(hit_tasks) and node.get("task_id") in hit_tasks
        scored.append({
            "node_id": nid,
            "node_code": str(node.get("node_code") or ""),
            "node_name": name,
            "score": final,
            # ★ 标签按**标题证据**给，不按加了任务加分的总分：
            #   总分 105 被截成 100 就标 EXACT，会让「任务名对上」看起来像
            #   「小节名与知识点名完全一致」——两者对老师的意义完全不同。
            "match": (
                "EXACT" if leaf_score >= 100
                else "STRONG" if leaf_score >= AUTO_FILL_SCORE
                else "TASK" if (node.get("task_id") in hit_tasks
                                or final >= TASK_FLOOR_SCORE)
                else "WEAK"
            ),
            # ★ 自动补挂要的是「最末一段标题的证据」，不是任务基线：
            #   这两个字段只给 `auto_fill_nodes` 用，不进提示词。
            "name_score": leaf_score,
            "prefix_hit": leaf_prefix,
            # ★ 是否属于本块认定的任务。自动补挂必须看它：
            #   跨任务节点的名字可能真的包含小节名（「传动轴的尺寸公差检测项目」
            #   里就有「尺寸公差」），但那是另一章的内容。
            "task_matched": task_matched,
            # ★ 只用于排序：同分时把「正文真的在讲它」的点排前面。
            #   不并进 score —— 分数是**标题证据**的度量，掺进正文会让
            #   「任务基线 55 + 正文 20」看起来和「标题强匹配 75」一样可信。
            "_text_ratio": ratio,
        })

    # ★ 同分按 node_id 升序：同一份资料重复解析要得到同一个顺序，
    #   否则「上次第一条是 A、这次是 B」会让老师以为系统在乱跳。
    scored.sort(key=lambda x: (-x["score"], -x["_text_ratio"], x["node_id"]))
    for item in scored:
        item.pop("_text_ratio", None)
    return scored[:limit]


def auto_fill_nodes(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """模型没给建议时的兜底：只取**标题**能对上的。

    判据（三者同时满足）：
      · `task_matched`（属于本块认定的任务；没有认定任务时该字段为 False，
        此时不要求）或没有任何任务被认定；
      · `name_score >= 85`（标题强证据）或 `prefix_hit`（小节名是知识点名的
        前半段，如「标准与标准化」→「标准化的概念」）。

    ★ 用 `name_score` 而不是总分：任务基线分（55）会把整个任务的点都算进来，
      那是给模型的候选范围，不是「可以自动挂接」的证据。
    """
    has_task = any(c.get("task_matched") for c in candidates)
    return [
        c for c in candidates
        if (not has_task or c.get("task_matched"))
        and (c.get("name_score", 0) >= AUTO_FILL_SCORE or c.get("prefix_hit"))
    ]


# ══════════════════════════════════════════════════════════════
#  待匹配知识卡 → 知识点（2026-12-01）
# ══════════════════════════════════════════════════════════════

def _entry_segments(title: str, content: str) -> list[str]:
    """知识卡的「标题 + 首句」当作小节名来打分。

    ★ 知识卡没有 `heading_path`，但它有标题和正文首句；这两处正是
      老师写卡时给出的语义线索。只用**开头一两句**：整段正文的二元组
      重合会让「凡是提到公差」的卡都命中「尺寸公差」，那是噪音。
    """
    segs: list[str] = []
    if str(title or "").strip():
        segs.append(str(title).strip())
    text = str(content or "").strip()
    if text:
        head = re.split(r"[。；;！!？?\n]", text, maxsplit=2)
        for part in head[:2]:
            part = part.strip()
            if part:
                segs.append(part[:60])
    return segs


def match_entry_nodes(
    *,
    title: str,
    content: str,
    nodes: Iterable[Any],
    limit: int = DEFAULT_LIMIT,
) -> list[dict[str, Any]]:
    """待匹配知识卡 → 候选知识点（确定性，不调模型）。

    ★ 复用 `_name_score` / `_task_score` / `_text_ratio`，与资料块的
      标题匹配**同一套口径**：两处各写一套分数，老师会看到同一句话
      在两个界面得到不同归属。

    返回按分数降序，每项：
        {node_id, name, code, score, label, reason}
    """
    segs = _entry_segments(title, content)
    body = str(content or "")
    out: list[dict[str, Any]] = []
    for node in nodes:
        name_score, prefix = _name_score(segs, node.name)
        task_score = (
            _task_score(segs, node.task.name) if getattr(node, "task", None) else 0
        )
        text = _text_ratio(node.name, body)
        score = min(100, name_score + int(round(TEXT_BONUS_MAX * text)))
        # 只命中任务名：同任务的点都算候选，但停在 TASK 档，不自动挂。
        if score < TASK_FLOOR_SCORE and task_score >= 80:
            score = TASK_FLOOR_SCORE
        if score < MIN_SCORE:
            continue
        reason = (
            "标题完全一致" if name_score >= 100
            else "标题包含该知识点" if name_score >= 90
            else "标题与知识点高度重合" if name_score >= 80
            else "正文多处出现该知识点" if score >= TASK_FLOOR_SCORE
            else "弱相关"
        )
        out.append({
            "node_id": node.pk,
            "name": node.name,
            "code": node.code,
            "score": score,
            "label": match_label(score),
            "reason": reason,
            "prefix_hit": bool(prefix),
        })
    out.sort(key=lambda x: (-x["score"], x["node_id"]))
    return out[:limit]


def is_confident_match(candidates: list[dict[str, Any]]) -> bool:
    """能否**自动挂接**：最高分达到自动线，且明显高于第二名。

    ★ 只差 1-5 分就自动挂，等于把「二选一」交给随机数；宁可不挂，
      让老师一眼看到两个候选。
    """
    if not candidates:
        return False
    top = candidates[0]
    if top["score"] < AUTO_FILL_SCORE:
        return False
    if len(candidates) > 1 and top["score"] - candidates[1]["score"] < 10:
        return False
    return True
