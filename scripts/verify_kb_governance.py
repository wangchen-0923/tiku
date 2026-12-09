# -*- coding: utf-8 -*-
"""知识库治理链路的验收（方案 49 阶段二 B5）。

    python scripts/verify_kb_governance.py

七组判据（都可复算，不用"看起来对"）：
  G1 块质量档案：三列存在且带 db_default；缺陷带带 start/end；C 级占比
  G2 引文四档：照抄→EXACT；纠正形近字→NEAR_MISS；改写→PARAPHRASE；编造→FABRICATED
  G3 脏带归因：命中污染区间时 block_factor 降、citation_factor 不倒扣
  G4 四因子置信度：可分解、落在 [0,1]、编造时明显低
  G5 去重闸门：同知识点同内容 → skipped(DUPLICATE_EXISTING) + 补绑
  G6 修订防护：45→46 被拒（受保护 token 不守恒）；压人→压入 通过
  G7 边界决策：跨任务/表格块由规则直判 KEEP，不调 AI
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / ".devdeps"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

PASS = 0
FAIL = 0
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK {name}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        FAILS.append(name)
        print(f"  FAIL {name}" + (f"  —— {detail}" if detail else ""))


def g1_block_quality() -> None:
    print("\n【G1 · 块质量档案】")
    from apps.knowledge.models import KnowledgeSourceBlock

    fields = {f.name: f for f in KnowledgeSourceBlock._meta.get_fields()}
    for col in ("quality_grade", "quality_defects", "quality_anchors"):
        check(f"{col} 列存在", col in fields)
    # db_default 是硬要求：迁移窗口期旧 ORM 的 INSERT 不会撞 NOT NULL
    for col in ("quality_grade", "quality_defects", "quality_anchors"):
        f = fields.get(col)
        check(f"{col} 带 db_default", getattr(f, "db_default", None) is not None,
              str(getattr(f, "db_default", None)))

    rows = list(KnowledgeSourceBlock.objects.filter(
        deleted_at__isnull=True).values("quality_grade", "quality_defects"))
    check("活块数量 > 0", len(rows) > 0, f"blocks={len(rows)}")
    with_def = [r for r in rows if r["quality_defects"]]
    bad = [d for r in with_def for d in r["quality_defects"] if "start" not in d or "end" not in d]
    check("缺陷带都带 start/end", not bad, f"bad={len(bad)}")
    c = sum(1 for r in rows if r["quality_grade"] == "C")
    check("C 级块占比 < 2%（结构性废块应极少）", c / max(len(rows), 1) < 0.02,
          f"C={c}/{len(rows)}")


def g2_quote_tiers() -> None:
    print("\n【G2 · 引文四档】")
    from apps.knowledge.block_quality import (
        TIER_EXACT, TIER_FABRICATED, TIER_NEAR, TIER_PARAPHRASE, tier_of,
    )

    block = "…安装时将内圈压人轴颈，切勿敲击外圈。轴承的分类及应用"
    t, _ = tier_of("安装时将内圈压人轴颈", block)
    check("照抄原文（含错字）→ EXACT", t == TIER_EXACT, t)
    t, r = tier_of("安装时将内圈压入轴颈", block)
    check("纠正形近字 → NEAR_MISS", t == TIER_NEAR, f"{t} ratio={r}")
    t, r = tier_of("安装时把内圈压到轴颈上，不要敲外圈", block)
    check("同义改写 → PARAPHRASE", t == TIER_PARAPHRASE, f"{t} ratio={r}")
    t, r = tier_of("轴承的预紧可以提高主轴刚度", block)
    check("无出处 → FABRICATED", t == TIER_FABRICATED, f"{t} ratio={r}")


def g3_dirty_span() -> None:
    print("\n【G3 · 脏带归因】")
    from apps.knowledge.block_quality import block_factor, hit_dirty_span

    block = ("009任务一分析二级齿轮减速器中轴的力学性能——金属材料的性能。"
             "金属材料分为使用性能和工艺性能。")
    defects = [{"code": "HEADER", "start": 0, "end": 30}]
    check("引用页眉段 → 命中脏带",
          hit_dirty_span("任务一分析二级齿轮减速器中轴的力学性能", block, defects))
    check("引用干净段 → 不命中脏带",
          not hit_dirty_span("金属材料分为使用性能和工艺性能", block, defects))
    check("B 级块 + 命中脏带 → block_factor 0.85",
          abs(block_factor("B", True) - 0.85) < 1e-9)
    check("A 级块 + 干净 → block_factor 1.0",
          abs(block_factor("A", False) - 1.0) < 1e-9)
    check("C 级块 → block_factor 0（只有结构性废块）",
          abs(block_factor("C", False)) < 1e-9)


def g4_confidence() -> None:
    print("\n【G4 · 四因子置信度】")
    from apps.knowledge.block_quality import confidence_of

    hi = confidence_of(model_confidence=0.9, citation_factor=1.0, block=1.0)
    lo = confidence_of(model_confidence=0.9, citation_factor=0.0, block=1.0)
    check("逐字命中 → 高置信", hi >= 0.95, f"{hi}")
    check("编造 → 明显低", lo < 0.65, f"{lo}")
    mid = confidence_of(model_confidence=0.9, citation_factor=0.80, block=0.95)
    check("改写 → 居中", lo < mid < hi, f"{mid}")
    for v in (hi, lo, mid):
        check("取值落在 [0,1]", 0.0 <= v <= 1.0, str(v))


def g5_dedupe() -> None:
    print("\n【G5 · 去重闸门】")
    from apps.knowledge.import_service import normalize_content_for_dedupe

    a = "标准化是实现互换性生产的重要技术措施。"
    b = "标准化是实现互换性生产的重要技术措施"
    c = "标准化 是实现互换性生产的 重要技术措施．"
    check("末尾标点差异 → 判同一段", normalize_content_for_dedupe(a) == normalize_content_for_dedupe(b))
    check("空白/全角差异 → 判同一段", normalize_content_for_dedupe(a) == normalize_content_for_dedupe(c))
    d = "标准化是实现互换性生产的重要技术措施之一"
    check("实质不同 → 不判同一段", normalize_content_for_dedupe(a) != normalize_content_for_dedupe(d))

    import inspect
    from apps.knowledge import import_service
    src = inspect.getsource(import_service.commit_candidates)
    check("入库闸门含 DUPLICATE_EXISTING", "DUPLICATE_EXISTING" in src)
    check("命中重复后补绑 BlockRef", "bound_block_ids" in src)


def g6_revision_guard() -> None:
    print("\n【G6 · 修订防护】")
    from apps.knowledge.revise_service import check_revision

    ok, why = check_revision("45钢的含碳量为0.45%", "46钢的含碳量为0.45%")
    check("牌号 45→46 被拒", not ok, why)
    ok, why = check_revision("安装时将内圈压人轴颈", "安装时将内圈压入轴颈")
    check("形近字 压人→压入 通过", ok, why)
    ok, why = check_revision("强度是指抵抗永久变形的能力", "强度是指抵抗永久变形的能力。" * 3)
    check("长度暴增（整段重写）被拒", not ok, why)


def g8_change_level() -> None:
    """逐条落地：整块校验过不去时，单条仍能落地，且单条自己也要过防护。"""
    print("\n【G8 · 修订逐条落地（纯函数，不花 AI）】")
    from apps.knowledge.revise_service import apply_change_level

    text = "附表2（摘自GB/T11544—2012) mm\n[2］ 45钢 IT7  情轮"
    out, applied, rejects = apply_change_level(text, [
        {"before": "[2］", "after": "[2]"},
        {"before": "2012)", "after": "2012）"},
        {"before": "45钢", "after": "46钢"},          # 受保护 token 不守恒
        {"before": "情轮", "after": ""},               # 删除类
        {"before": "不存在", "after": "x"},            # 原文没有
    ])
    codes = [c["before"] for c in applied]
    check("括号全半角落地", "[2］" in codes, str(codes))
    check("右括号全半角落地", "2012)" in codes, str(codes))
    check("牌号 45→46 被拒", any("受保护 token" in r["reason"] for r in rejects))
    check("删除类被拒（不假装没看见）",
          any("删除类" in r["reason"] for r in rejects))
    check("原文不存在被拒", any("不唯一或不存在" in r["reason"] for r in rejects))
    check("落地后原文确实变了", "45钢" in out and "[2]" in out and "[2］" not in out, out[:40])

    # before 不唯一 → 不敢定位
    dup = "公差 公差"
    _, a2, r2 = apply_change_level(dup, [{"before": "公差", "after": "偏差"}])
    check("before 不唯一 → 整条跳过", not a2 and any("不唯一" in x["reason"] for x in r2))

    # 长度守卫：逐条落地后涨太多 → 整块退回
    # ★ 样例必须让 `before` 唯一（否则先被"不唯一"拦下，测不到长度守卫；
    #   第一次就写成 "甲"*100 全同字，白测一场）
    long_text = "甲" + "乙" * 99
    _, a3, r3 = apply_change_level(long_text, [{"before": "甲", "after": "丙" * 100}])
    check("逐条落地后长度超限 → 整块退回",
          not a3 and any("长度变化" in x["reason"] for x in r3), str(r3)[:80])


def g7_boundary_rule() -> None:
    print("\n【G7 · 边界决策规则直判】")
    import inspect

    from apps.knowledge import boundary_decider
    src = inspect.getsource(boundary_decider.decide_boundaries)
    check("跨任务由规则直判（不调 AI）", "跨任务，程序直判" in src)
    check("表格块由规则直判", "涉及表格块，程序直判" in src)
    check("AI 失败时保守不合并", "AI_FAILED" in src)
    check("模型漏答按 KEEP（不许默认合并）", "模型未作答" in src)


def main() -> int:
    print("=" * 60)
    print("知识库治理链路验收（方案 49 阶段二）")
    print("=" * 60)
    g1_block_quality()
    g2_quote_tiers()
    g3_dirty_span()
    g4_confidence()
    g5_dedupe()
    g6_revision_guard()
    g8_change_level()
    g7_boundary_rule()
    print("\n" + "=" * 60)
    print(f"PASS {PASS} / FAIL {FAIL}")
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print(f"  - {f}")
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
