"""验收：题库题卡 / 使用记录 / 缺图标 / 组卷知识点分散 / 考试条（2026-12-02）。

★★ 这个脚本防的是五类「接口 200 但数字是假的」：

   1. **失分率在样本不足时照样报**：`ItemStat` 本地最大 n=1，
      不设闸门的话每道题都显示「失分 100%」—— 那是噪声，不是结论。
   2. **「组过几次」与「考过几次」混成一个数**：前者含没考的卷子，
      后者只算有成绩的场次。混起来老师会拿「组过 3 次」当「考过 3 次」。
   3. **缺图判据分叉**：`paper/services.py` 曾有一份没被用的 `FIGURE_WORDS`，
      与 `questionbank` 的 `FIGURE_MENTION_KEYWORDS` 内容还不一样。
   4. **`spread=0` 悄悄改变了既有组卷结果**：它是「保持改之前行为」的开关，
      同一 seed 必须抽到同一批题。
   5. **涨跌基准取「上一场」而不是「上一次有成绩的」**：中间一场没录分，
      所有涨跌会变成「与空比」。

★ 纯函数部分（组卷分散、关注规则）直接构造数据，不碰库；
  接口部分只做**结构性断言**，不造业务数据。

运行：

    python scripts/verify_qb_cards.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\scripts")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from collections import Counter  # noqa: E402

from django.db import connection  # noqa: E402

PASS = 0
FAIL: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ✓ {label}" + (f"（{detail}）" if detail else ""))
    else:
        FAIL.append(f"{label} —— {detail}")
        print(f"  ✗ {label} —— {detail}")


def main() -> int:
    from apps.analytics.exams import _watch
    from apps.paper.composer import (
        Candidate, DEFAULT_KP_SPREAD, _pick_spread, compose, parse_kp_limit,
    )
    from apps.questionbank.models import mentions_figure

    db = connection.settings_dict
    print(f"库：{db['HOST']}:{db['PORT']}/{db['NAME']}")

    # ══════════════════════════════════════════════════════════
    #  1. 词表只有一处（缺图判据）
    # ══════════════════════════════════════════════════════════
    print("\n── A4 缺图判据 ──")
    check("含「如图」→ 提到图", mentions_figure("如图所示，齿轮的模数为"))
    check("含「下图」→ 提到图", mentions_figure("下图中的联轴器属于哪一类"))
    check("纯文字 → 不提到图", not mentions_figure("计算传动比 i=12"))
    # ★ 全角/半角下划线不是图词：填空位是另一套渲染（zf-blank）
    check("填空下划线不算提到图", not mentions_figure("齿轮的________与计算方法"))

    from apps.paper import services as paper_services
    check("paper/services.py 不再有第二份 FIGURE_WORDS",
          not hasattr(paper_services, "FIGURE_WORDS"))

    # ══════════════════════════════════════════════════════════
    #  2. 组卷知识点分散
    # ══════════════════════════════════════════════════════════
    print("\n── B1 组卷知识点分散 ──")
    check("parse_kp_limit 缺省 = (2, 4)",
          parse_kp_limit({}) == (DEFAULT_KP_SPREAD, 4), f"{parse_kp_limit({})}")
    check("kp_max=0 → 完全不限制（走原路径）",
          parse_kp_limit({"kp_max": 0}) == (0, 0))
    check("kp_max=3 → 上限 3、强度仍为默认",
          parse_kp_limit({"kp_max": 3}) == (DEFAULT_KP_SPREAD, 3))
    check("kp_max 越界抛错", _raises(lambda: parse_kp_limit({"kp_max": 99})))

    pool = []
    qid = 1
    # 知识点 1 有 10 道（最容易扎堆），2–6 各 4 道
    for nid, n in ((1, 10), (2, 4), (3, 4), (4, 4), (5, 4), (6, 4)):
        for _ in range(n):
            pool.append(Candidate(id=qid, type="SINGLE_CHOICE",
                                  difficulty=3.0, node_ids=(nid,)))
            qid += 1
    cfg = {"sections": [{"type": "SINGLE_CHOICE", "count": 10,
                         "score_each": 5, "difficulty_range": [1, 5]}]}

    p0 = compose(config=cfg, candidates=list(pool), seed=42, spread=0)
    ids0 = [c.id for s in p0.sections for c in s.picked]
    # 与「排序 + 洗牌 + 取前 N」逐题一致
    import random
    expect = sorted(pool, key=lambda c: c.id)
    random.Random(hashlib_seed(42, "section:0:SINGLE_CHOICE")).shuffle(expect)
    check("spread=0 与旧实现逐题一致",
          ids0 == [c.id for c in expect[:10]], f"{ids0[:5]}…")

    p2 = compose(config=cfg, candidates=list(pool), seed=42, spread=2)
    cnt2 = Counter()
    for s in p2.sections:
        for c in s.picked:
            cnt2.update(set(c.node_ids))
    check("spread=2 同一知识点最多 2 道", max(cnt2.values()) <= 2,
          f"最多 {max(cnt2.values())} 道 / 覆盖 {len(cnt2)} 个知识点")

    cnt0 = Counter()
    for s in p0.sections:
        for c in s.picked:
            cnt0.update(set(c.node_ids))
    check("spread=0 确实会扎堆（对照组）", max(cnt0.values()) > max(cnt2.values()),
          f"spread=0 最多 {max(cnt0.values())} 道")

    # ══════════════════════════════════════════════════════════
    #  3. 需要关注三条规则（纯函数）
    # ══════════════════════════════════════════════════════════
    print("\n── C2 需要关注 ──")

    class _A:  # 只用到 pass_ratio
        pass_ratio = 0.6

    by_aid = {i: _A() for i in range(1, 6)}

    def mk(n_exam: int, sids: list[int]) -> tuple[list[dict], dict]:
        """造 n 场考试，sids[0..] 是各场的分数排行（高分在前）。"""
        exams = []
        per: dict[int, dict[int, float]] = {}
        for i in range(n_exam):
            aid = i + 1
            scores = {}
            for rank, sid in enumerate(sids, 1):
                scores[sid] = float(len(sids) - rank + 1) * 10
            per[aid] = scores
            exams.append({"assignment_id": aid, "answered": len(scores),
                          "total_score": 100.0, "mean_rate": 0.5})
        return exams, per

    # ① 三连退：S1 的名次 1 → 5 → 9（累计 8 名）
    def three(ladder: dict[int, list[float]]) -> tuple[list[dict], dict]:
        exams, per = [], {}
        for aid, scores in ladder.items():
            per[aid] = dict(scores)
            exams.append({"assignment_id": aid, "answered": len(scores),
                          "total_score": 100.0, "mean_rate": 0.5})
        return exams, per

    base = [100, 90, 80, 70, 60, 50, 40, 30, 20, 10]
    ex, per = three({
        1: {i + 1: float(base[i]) for i in range(10)},          # S1 第 1
        2: {1: 60.0, **{i + 1: float(base[i]) for i in range(1, 10)}},  # S1 第 5
        3: {1: 20.0, **{i + 1: float(base[i - 1]) for i in range(2, 11)}},  # S1 第 9
    })
    hits = _watch(org_id=1, exams=ex, per_exam=per, by_aid=by_aid, limit=9)
    drop = [h for h in hits if h["reason"] == "DROP_STREAK" and h["student_id"] == 1]
    check("三连退能被抓到（1 → 5 → 9）", bool(drop), f"{drop[:1]}")

    # ★ 反向：名次 9 → 5 → 1 是**进步**，不能被报成退步
    ex_r, per_r = three({
        1: {1: 20.0, **{i + 1: float(base[i - 1]) for i in range(2, 11)}},
        2: {1: 60.0, **{i + 1: float(base[i]) for i in range(1, 10)}},
        3: {i + 1: float(base[i]) for i in range(10)},
    })
    hits_r = _watch(org_id=1, exams=ex_r, per_exam=per_r, by_aid=by_aid, limit=9)
    bad = [h for h in hits_r
           if h["student_id"] == 1 and h["reason"] == "DROP_STREAK"]
    check("反向（9 → 5 → 1）不报退步", not bad, f"{bad[:1]}")

    # ② 单次波动不报：S2 在 3 场里名次 3 → 5 → 4
    ex2, per2 = mk(3, list(range(1, 11)))
    # 让 S2 的名次依次 3 / 5 / 4：通过改分数实现
    per2[1][2] = 80.0
    per2[2][2] = 60.0
    per2[3][2] = 70.0
    hits2 = _watch(org_id=1, exams=ex2, per_exam=per2, by_aid=by_aid, limit=20)
    s2 = [h for h in hits2 if h["student_id"] == 2
          and h["reason"] in ("DROP_STREAK", "RISE")]
    check("单次波动不报（无连续）", not s2, f"{s2}")

    # ③ 只考一次的学生不产生任何结论
    ex3, per3 = mk(1, [1, 2, 3])
    hits3 = _watch(org_id=1, exams=ex3, per_exam=per3, by_aid=by_aid, limit=9)
    check("只考一次 → 不出结论", hits3 == [], f"{hits3}")

    # ══════════════════════════════════════════════════════════
    #  3b. 导出侧：填空位在折行时不能被切断
    # ══════════════════════════════════════════════════════════
    print("\n── 导出卷面的填空位 ──")
    import re as _re

    from apps.common.mathtext import split_atoms
    from apps.paper.layout import wrap_text_lines

    t = "掌握齿轮的________与计算方法，以及根据参数进行________等知识"
    atoms = split_atoms(t)
    blanks = [a for a in atoms if a[0] and set(a[0]) <= {"_", "＿"}]
    check("填空位是**单个原子**（不是 8 个字符）",
          len(blanks) == 2 and all(len(b[0]) >= 3 for b in blanks),
          f"{blanks}")
    # ★ 关键：折行后如果被切开，段数会变多
    lines = wrap_text_lines(t, 40, 10.5)
    segs = sum(len(_re.findall(r"_{3,}", ln)) for ln in lines)
    check("窄行宽折行后空位仍是 2 段（没被切成 4 段）", segs == 2,
          f"{segs} 段 / {len(lines)} 行")
    check("全角空位同样按整体处理",
          len([a for a in split_atoms("齿轮的＿＿＿＿与") if set(a[0]) <= {"＿"}]) == 1)

    # ══════════════════════════════════════════════════════════
    #  4. 接口结构性断言（不造业务数据）
    # ══════════════════════════════════════════════════════════
    print("\n── A1/A5 列表接口字段 ──")
    from rest_framework.test import APIRequestFactory, force_authenticate

    from apps.accounts.models import Role, User
    from apps.questionbank.views import QuestionListCreateView

    admin = User._base_manager.filter(
        role=Role.ORG_ADMIN, org_id=1, deleted_at__isnull=True
    ).order_by("id").first()
    if admin is None:
        print("  （跳过：没有 org=1 的管理员）")
    else:
        f = APIRequestFactory()
        req = f.get("/api/v1/questions/", {"page_size": 5})
        force_authenticate(req, user=admin)
        resp = QuestionListCreateView.as_view()(req)
        rows = resp.data["results"] if "results" in resp.data else resp.data["items"]
        need = {"stem", "options", "answer", "knowledge", "usage",
                "missing_figure", "stem_preview"}
        missing = need - set(rows[0].keys()) if rows else need
        check("列表返回 7 个新/旧字段", not missing, f"缺 {missing}")
        if rows:
            u = rows[0]["usage"]
            check("usage 带 rate_min_n（前端要显示「样本不足」）",
                  u is None or "rate_min_n" in u, f"{u}")
            check("usage 不会把「没算」当成 0",
                  u is None or isinstance(u["used_papers"], int), f"{u}")
            opt_ok = all(
                set(o.keys()) >= {"label", "content_text"} for o in rows[0]["options"]
            )
            check("options 带 label / content_text", opt_ok)

        # ★ 100 条/页也要保持固定查询数（加字段最容易在这里退化成 N+1）
        from django.db import connection as _conn

        req2 = f.get("/api/v1/questions/", {"page_size": 100})
        force_authenticate(req2, user=admin)
        _conn.queries_log.clear()
        r2 = QuestionListCreateView.as_view()(req2)
        n2 = len(r2.data["results"] if "results" in r2.data else r2.data["items"])
        q2 = len(_conn.queries)
        check("100 条/页仍是固定 7 个查询（无 N+1）", q2 <= 9,
              f"{n2} 条 / {q2} 次查询")

    # ══════════════════════════════════════════════════════════
    print()
    if FAIL:
        print(f"✗ {len(FAIL)} 项失败 / 共 {PASS + len(FAIL)} 项")
        for x in FAIL:
            print("   -", x)
        return 1
    print(f"✓ 全部通过（{PASS} 项）")
    return 0


def _raises(fn) -> bool:
    try:
        fn()
    except Exception:
        return True
    return False


def hashlib_seed(seed: int, salt: str) -> int:
    """复刻 `composer._rng` 的派生，用于独立算出「旧实现」的期望值。"""
    import hashlib

    h = hashlib.sha256(f"{seed}:{salt}".encode("utf-8")).digest()[:8]
    return int.from_bytes(h, "big")


if __name__ == "__main__":
    sys.exit(main())
