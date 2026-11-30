"""同题答案聚类（P1-8）：把写法相同/相近的作答归到一组，供教师组织复核。

★★ 这个模块**只做组织**，不产生任何分数、不提供「一键套分」。

   依据 `docs/AI阅卷升级-技术调研与方案储备.md` 5.2 章（arXiv:2606.28872）：
   embedding 相似度与分数相似度只有「modest」关系，聚类结果
   **score-enriched but not score-equivalent**。同一簇里既有满分也有零分
   是常见现象——因为「写得像」不等于「对得一样」。

   所以本模块的产品定位是：
     · 教师看到「这 12 个人写法一样」→ 一起看、快速过，**逐份给分**；
     · 同一簇内已给分数的**分散程度**反而是一个信号：
       分散大说明这道题的评分标准本身有歧义，值得教研看一眼。
   任何「给一簇打一次分批量套用」的能力都**必须先在本校已评分样本上
   验证 score-equivalence**（P2-13），在那之前不提供。

★★ 为什么不用 embedding：

   `apps/ai/providers` 目前没有 `embed()`（`openai_compat` 只有 chat 通路），
   `KnowledgeEntry.embedding` 是 JSONField 而非 vector 列。硬等 embedding
   会让这个能力无限期搁置。

   降级方案按「先用确定性规则，再用便宜的近似」：

     L0 归一化等价键：NFKC + 去空白/标点 + 数值分数化
        （`0.5` / `1/2` / `０.５` 落进同一个键）。**零误报**。
     L1 字符 bigram 的 Jaccard 相似度：对**答案**这种短文本，
        它比 SimHash 稳得多。实测同一答案的两种写法 J≈0.65，
        而不同答案 J≈0.0；SimHash 在这两段上汉明距离 14，
        按题目去重的阈值（6）会判成「不相似」——工具选错了场景。

        ★ 不用 embedding：`apps/ai/providers` 目前没有 `embed()`
          （`openai_compat` 只有 chat 通路），硬等它会把这个能力
          无限期搁置。Jaccard 纯 stdlib、零成本、结果可解释。
"""
from __future__ import annotations

import logging
import re
import unicodedata
from decimal import Decimal
from fractions import Fraction
from typing import Any

from apps.common.constants import SCORE_FINAL_STATES

logger = logging.getLogger(__name__)

#: 近邻合并的相似度门槛（字符 bigram Jaccard）。
#: ★ 0.6 的来历：同一答案的两种写法实测 ≈0.65，不同答案 ≈0.0。
#:   调高会漏并（教师看到两个几乎一样的簇），调低会误并（一簇里混着
#:   不同答案，反而更慢）。
DEFAULT_SIMILARITY_MIN = 0.6

#: 同一簇内成员展示上限（教师看的是代表与名单，不需要一次拉全班）。
MAX_MEMBERS_PER_CLUSTER = 50

#: 一次聚类最多处理的学生数（防止一个大班把两两比较拖慢）。
MAX_STUDENTS = 200

_WS_RE = re.compile(r"\s+")
#: 只去「纯排版」标点，保留能表达结构的符号（如 = + - / 已在数值化里处理）
_PUNCT_RE = re.compile(
    r"[，。、；：！？,.;:!?\"'“”‘’（）()\[\]【】《》<>·…—]+"
)
_NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
_FRAC_RE = re.compile(r"(-?\d+)\s*/\s*(-?\d+)")


def normalize_answer(text: str) -> str:
    """归一化一份作答，得到「写法不同但意思相同」的等价键。

    ★ 只做**可解释**的归一化，不做同义词替换：
      「屈服极限」与「ReL」在这里**不会**合并（那需要语义判断）。
      把不该合并的合并了，教师会看到一簇里混着不同答案，反而更慢。

    ★★ 数值化必须在**去标点之前**做：`0.5` 的小数点也是标点，
      先删标点会把它变成 `05` → `5`，于是 `0.5` 与 `5` 被并成一簇。
      这类错误不报错，只会让教师看到「0.5 分和 5 分写成一样」。
    """
    s = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    if not s:
        return ""
    compact = _WS_RE.sub("", s)

    # ① 先数值化（标点还在：小数点、除号/斜杠都是数值的一部分）
    frac = _FRAC_RE.fullmatch(compact)
    if frac:
        try:
            a, b = int(frac.group(1)), int(frac.group(2))
            if b != 0:
                return f"num:{Fraction(a, b)}"
        except (ValueError, ZeroDivisionError):
            pass
    if _NUM_RE.fullmatch(compact):
        try:
            return f"num:{Fraction(compact).limit_denominator(10000)}"
        except (ValueError, ZeroDivisionError):
            pass

    # ② 再清排版标点
    return _PUNCT_RE.sub("", compact)


def _answer_of(answer_json: Any) -> str:
    """从 `answer_json` 取一份可读的作答文本（主观小问优先）。"""
    if not isinstance(answer_json, dict):
        return ""
    parts: list[str] = []
    subs = answer_json.get("subs")
    if isinstance(subs, dict):

        def _no(x: Any) -> int:
            try:
                return int(x)
            except (TypeError, ValueError):
                return 0

        for no in sorted(subs, key=_no):
            v = subs[no]
            if not isinstance(v, dict):
                continue
            t = str(v.get("text") or "").strip()
            if t:
                parts.append(t)
            for b in v.get("blanks") or []:
                if str(b or "").strip():
                    parts.append(str(b).strip())
    if not parts:
        for key in ("text", "answer_text", "content"):
            v = answer_json.get(key)
            if isinstance(v, str) and v.strip():
                parts.append(v.strip())
                break
    return "\n".join(parts).strip()


def _bigrams(s: str) -> set[str]:
    """字符 bigram 集合。单字答案退化为单元素集合。"""
    if not s:
        return set()
    if len(s) == 1:
        return {s}
    return {s[i:i + 2] for i in range(len(s) - 1)}


def similarity(a: str, b: str) -> float:
    """两段归一化文本的 bigram Jaccard 相似度（0~1）。"""
    A, B = _bigrams(a), _bigrams(b)
    if not A or not B:
        return 0.0
    return len(A & B) / len(A | B)


def cluster_texts(
    items: list[dict[str, Any]], *,
    similarity_min: float = DEFAULT_SIMILARITY_MIN,
) -> list[dict[str, Any]]:
    """把 `[{"student_id": ..., "text": "..."}]` 聚成若干簇。

    返回 `[{"method", "normalized", "sample", "members", "size"}]`，
    `method` 是 `exact`（归一化键相同）/ `near`（相似度达标）/ `blank`。

    ★ 两段式：先按归一化键精确分桶（零误报），再对大桶做近邻合并。
      近邻合并拿**簇代表**去比，不是两两全比：既快，也避免链式合并
      （A≈B、B≈C 但 A 与 C 差很远时，不会把三份合成一簇）。
    """
    buckets: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        key = normalize_answer(it.get("text") or "")
        buckets.setdefault(key, []).append(it)

    # 空作答单独成簇（教师最需要先看到「谁交了白卷」）
    out: list[dict[str, Any]] = []
    blank = buckets.pop("", [])
    if blank:
        out.append({
            "method": "blank", "normalized": "", "sample": "",
            "members": blank, "size": len(blank),
        })

    # 人数多的桶先成为代表：大簇先成型，小簇再挂靠
    keys = sorted(buckets, key=lambda k: (-len(buckets[k]), -len(k)))

    groups: list[dict[str, Any]] = []
    for k in keys:
        placed = False
        for g in groups:
            if similarity(k, g["rep"]) >= similarity_min:
                g["keys"].append(k)
                placed = True
                break
        if not placed:
            groups.append({"rep": k, "keys": [k]})

    for g in groups:
        members: list[dict[str, Any]] = []
        for k in g["keys"]:
            members.extend(buckets[k])
        out.append({
            "method": "exact" if len(g["keys"]) == 1 else "near",
            "normalized": g["rep"],
            "sample": str(members[0].get("text") or "")[:300],
            "members": members,
            "size": len(members),
        })
    return out


class AnswerClusterService:
    """同题答案聚类（只读，不写任何数据）。"""

    @staticmethod
    def clusters(
        *, org_id: int, assignment_id: int, paper_item_id: int,
        similarity_min: float = DEFAULT_SIMILARITY_MIN,
    ) -> dict[str, Any]:
        """列出某道题的学生作答簇。

        ★ **只读**：不写 `score_points`、不改状态、不产生任务。
          这是刻意的——聚类一旦能写数据，就离「自动套分」只差一行，
          而方案（5.2 章 / P2-13）明确禁止在没有 score-equivalence
          验证的前提下套分。
        """
        from apps.assignment.models import AssignmentStudent
        from apps.grading.models import ScoreResult
        from apps.paper.models import PaperItem
        from apps.response.models import Response

        item = (
            PaperItem.objects.for_org(org_id)
            .select_related("question")
            .filter(pk=paper_item_id)
            .first()
        )
        if item is None:
            raise ValueError("卷面题不存在或不属于本机构")

        rows = list(
            AssignmentStudent.objects.for_org(org_id)
            .filter(assignment_id=assignment_id, submitted_at__isnull=False)
            .order_by("student_no")[:MAX_STUDENTS]
        )
        if not rows:
            return {
                "paper_item_id": paper_item_id,
                "max_score": str(item.score),
                "total_students": 0, "answered": 0,
                "clusters": [], "note": _NOTE,
            }

        sids = [r.student_id for r in rows]
        responses = {
            r.student_id: r
            for r in Response.objects.for_org(org_id).filter(
                assignment_id=assignment_id,
                paper_item_id=paper_item_id,
                student_id__in=sids,
                superseded_by__isnull=True,
            )
        }
        scores = {
            s.student_id: s
            for s in ScoreResult.objects.for_org(org_id).filter(
                assignment_id=assignment_id,
                paper_item_id=paper_item_id,
                student_id__in=sids,
            ).exclude(state="VOID")
        }

        items: list[dict[str, Any]] = []
        for r in rows:
            resp = responses.get(r.student_id)
            text = _answer_of(getattr(resp, "answer_json", None))
            sr = scores.get(r.student_id)
            items.append({
                "student_id": r.student_id,
                "student_no": r.student_no,
                "student_name": r.student_name,
                "text": text,
                # ★★ `PENDING` 行的 `score` 是字段默认值 0，**不是**「给了 0 分」。
                #   只看「有没有这一行」就会把未批的学生显示成「0 分」，
                #   而老师看到 0 会以为已经判过了 —— 于是这一份再也不批。
                #   与「PENDING 首次录分撞非法状态迁移」是同一个坑。
                "score": (
                    str(sr.score)
                    if sr is not None and str(sr.state) in SCORE_FINAL_STATES
                    else None
                ),
                "state": str(sr.state) if sr is not None else "",
            })

        raw = cluster_texts(items, similarity_min=similarity_min)
        # 人数多的簇排前面：教师先看「一大片人怎么写」
        raw.sort(key=lambda c: (-len(c["members"]), c["method"]))

        clusters: list[dict[str, Any]] = []
        for idx, c in enumerate(raw, 1):
            mem = c["members"]
            graded = [
                Decimal(str(m["score"])) for m in mem
                if m.get("score") not in (None, "")
            ]
            clusters.append({
                "index": idx,
                "size": len(mem),
                "method": c["method"],
                "sample": c["sample"],
                "normalized": c["normalized"][:300],
                "members": mem[:MAX_MEMBERS_PER_CLUSTER],
                "truncated": max(0, len(mem) - MAX_MEMBERS_PER_CLUSTER),
                # ★ 同簇内的分数分散度：分散大 = 评分标准可能有歧义，
                #   这是**只展示**信号，不用来套分。
                "score_min": str(min(graded)) if graded else None,
                "score_max": str(max(graded)) if graded else None,
                "graded_count": len(graded),
            })

        return {
            "paper_item_id": paper_item_id,
            "max_score": str(item.score),
            "total_students": len(rows),
            "answered": sum(1 for i in items if (i["text"] or "").strip()),
            "clusters": clusters,
            "note": _NOTE,
        }


_NOTE = (
    "聚类只用于组织与核对，不提供「按簇套分」——"
    "依据：相似答案并不等价于相同得分。同簇内的分数分散度可以"
    "作为「这道题评分标准是否有歧义」的信号。"
)
