# -*- coding: utf-8 -*-
"""生成《零件测量-全量核实台账.md》：203 个知识点逐点结论 + 改动明细。

    python scripts/migrate/_gen_ljcl_ledger.py

结论口径（互斥，按严重程度优先级判定）：
    🔧 已更正   本轮查到实质问题并已写回
    ⚠ 口径差异 与现行国标存在表述/数值差异，但属教材口径或标准间不一致，登记不改
    ⊘ 案例数据 教材自编零件图与检测数据，无外部权威可对照，只做内部自洽核对
    ✅ 核实一致 与国标/权威资料一致，或属操作步骤类且与全库口径自洽
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]

PACK = Path("docs/教材/零件测量-知识体系包.json")
OUT = Path("docs/教材/零件测量-全量核实台账.md")

# ── 逐点结论（未列出的默认 ✅）───────────────────────────────────────
FIXED = {
    "LJCL-C02-T01-K04": "示值误差：「就是制造精度」→「反映制造精度」，补「同分度值下量程越大误差越大」",
    "LJCL-C03-T03-K07": "「取各截面所有读数中的最大值」→「取各截面圆度误差值中的最大值」",
    "LJCL-C03-T06-K02": "圆跳动第四类「给定方向的圆跳动」→「给定角度的斜向圆跳动」",
    "LJCL-C05-T03-K03": "中径 35.000 补条件 Tr40×10 与验算式 d2 = d − 0.5P",
}

DIFF = {
    "LJCL-C01-T01-K01": "定义按 GB/T 20000.1—2014 已改写为「按规定程序协商一致制定、供共同使用和重复使用的文件」；教材为旧定义，不改（题库依教材）",
    "LJCL-C01-T01-K02": "同上，标准化定义亦为旧口径",
    "LJCL-C01-T01-K03": "「行业标准在相应国家标准实施后自行废止」出自《标准化法实施条例》第十二条；2018 版《标准化法》只保留强制性国家标准，条文未再重复废止表述",
    "LJCL-C01-T02-K01": "公称尺寸符号：教材用 L/l（GB/T 1800.1—1997 口径），现行 GB/T 1800.1—2020 用 D/d；全库统一用 L/l，不改",
    "LJCL-C01-T02-K02": "同上，Lmax/lmax 为旧符号体系",
    "LJCL-C01-T02-K04": "同上，ES = Lmax − L 的写法随符号体系",
    "LJCL-C02-T01-K04": "±0.02 mm 与 JJG 30—2012 表 7 一致；GB/T 21389—2008 表 12 同规格（上限 150）为 ±0.03 —— 两份现行文件本身不一致，不改数值",
    "LJCL-C02-T01-K09": "零位偏差 ±0.002 mm 非标准条文，对应 GB/T 1216—2018 表 5「测微头最大允许误差 0～25 mm 为 3 μm」的实践口径",
    "LJCL-C02-T02-K02": "可换测头大 0.5 mm、预压 0.2～0.5 mm 为各校教材通行值，无统一国标",
    "LJCL-C03-T06-K02": "「轴向圆跳动」全库统一用词，GB/T 1182 称「端面圆跳动」；已在本轮改为「轴向（端面）」并列",
    "LJCL-C03-T06-K08": "同上，任务名与步骤中的「轴向」保留",
    "LJCL-C04-T02-K01": "「直接目测 Ra > 2.5、放大镜 Ra > 0.32」与三丰《检测表面粗糙度的常用方法》对照表逐字一致",
    "LJCL-C04-T02-K02": "视觉比较法区间 3.2～60 与 K01 的目测下限 2.5 来源不同（样块系列最低档 vs 目测可辨下限），各手册互不相同，两处均保留",
    "LJCL-C04-T02-K03": "触觉比较法 Ra 1～10 为教材口径，另有 0.63～10 等版本",
    "LJCL-C05-T01-K02": "管螺纹「一般为 55°」指米制管螺纹；美制 NPT 为 60°，教材未细分",
    "LJCL-C05-T01-K03": "螺距定义表述为「对应牙侧与中径线相交两点」，标准原文为「相邻两牙在中径线上对应两点」，含义一致",
    "LJCL-C05-T03-K01": "「内外螺纹以锥面贴紧不易松动」为课本原话（科普中国作「以梯形贴紧」），改了与课本对不上",
    "LJCL-C06-T01-K02": "未注公差按 IT12 为教材口径（GB/T 1804 按 f/m/c/v 四级给极限偏差）",
    "LJCL-C06-T02-K02": "同上",
    "LJCL-C06-T03-K01": "同上",
}

CASE = {c for c in []}
for ch, tasks in {
    "C06-T01": 12, "C06-T02": 11, "C06-T03": 10,
}.items():
    for i in range(1, tasks + 1):
        CASE.add(f"LJCL-{ch}-K{i:02d}")


def main() -> int:
    data = json.loads(PACK.read_text(encoding="utf-8"))
    rows: list[tuple[str, str, str, str, str, str]] = []
    cnt = {"fix": 0, "diff": 0, "case": 0, "ok": 0}

    for ch in data["chapters"]:
        for t in ch["tasks"]:
            for k in t["knowledge"]:
                code = k["code"]
                n = len(k["entries"])
                if code in FIXED:
                    mark, note = "🔧 已更正", FIXED[code]
                    cnt["fix"] += 1
                elif code in DIFF:
                    mark, note = "⚠ 口径差异", DIFF[code]
                    cnt["diff"] += 1
                elif code in CASE:
                    mark, note = "⊘ 案例数据", "教材自编零件图与检测数据，无外部权威可对照；已核算术自洽"
                    cnt["case"] += 1
                else:
                    mark, note = "✅ 核实一致", "与国标/权威资料一致，或与全库口径自洽"
                    cnt["ok"] += 1
                rows.append((f"项目{ch['seq']}", f"{t['seq']}", code, f"{k['name']}（{n} 条）", mark, note))

    total = sum(cnt.values())
    assert total == 203, f"知识点数对不上：{total}"

    lines: list[str] = []
    lines.append("# 《零件测量》全量核实台账")
    lines.append("")
    lines.append(f"> 覆盖 **203 个知识点 / 684 条条目**，逐条过筛，不是抽样。"
                 f"结论：🔧 已更正 {cnt['fix']} 点、⚠ 口径差异 {cnt['diff']} 点、"
                 f"⊘ 案例数据 {cnt['case']} 点、✅ 核实一致 {cnt['ok']} 点。")
    lines.append(">")
    lines.append("> 配套：`零件测量-国标校核记录.md`（第一轮，特征扫描 + 6 改 3 补）／"
                 "`零件测量-本轮核前快照-20261108-2.json`（本轮回滚点）")
    lines.append("")
    lines.append("## 一、怎么核的")
    lines.append("")
    lines.append("684 条逐条盲搜不可行（会退化成形式），改为**全量过筛 + 定向查证**：")
    lines.append("")
    lines.append("1. **全量通读**：684 条按章导出（`.logs/ljcl_ch1..6.txt`），逐条判断是否含硬事实"
                 "（数值、标准号、公式、等级、术语定义）。")
    lines.append("2. **分类处置**：")
    lines.append("   - 含硬事实 → 对照国标原文/权威资料，不一致才动；")
    lines.append("   - 操作步骤类（测量步骤、注意事项）→ 核对内部一致性（同任务内前后是否矛盾、"
                 "符号与取值是否对得上）；")
    lines.append("   - 教材案例数据（项目六）→ 只核算术与图样自洽。")
    lines.append("3. **存疑才检索**：对 8 个可能教错/数值存疑的点做定向联网检索，逐一落到文件或标准条文：")
    lines.append("   螺纹千分尺测头位置、游标卡尺示值误差、千分尺零位、数显卡尺精度、"
                 "螺纹千分尺零位、圆跳动分类、粗点画线、粗糙度方法对照表。")
    lines.append("")
    lines.append("**核完的结论：原条目绝大多数是对的。** 8 个疑点里有 6 个查实为正确"
                 "（例如螺纹千分尺「V 形在固定砧、锥形在活动测微螺杆端」与 GB/T 10932—2022 图 1 一致；"
                 "数显卡尺 ±0.03/±0.015/±0.005 与权威资料逐字吻合），只有 4 处需要改。")
    lines.append("")
    lines.append("## 二、本轮改了什么（4 处，均为文字，条数不变）")
    lines.append("")
    for code, i, old, new, why in [
        ("LJCL-C02-T01-K04", 0,
         "游标卡尺的示值误差就是游标卡尺本身的制造精度，如分度值 0.02 mm 的游标卡尺示值误差为 ±0.02 mm。",
         "游标卡尺的示值误差反映其本身的制造精度，分度值 0.02 mm 的游标卡尺示值误差一般为 ±0.02 mm；"
         "同一分度值下量程越大，允许的示值误差也越大。",
         "GB/T 21389—2008 表 12：分度值 0.02 的卡尺，量程上限 70 mm 为 ±0.02、150 mm 为 ±0.03、300 mm 为 ±0.04。"
         "原句把「分度值」直接等同于「示值误差」，且漏掉量程这个变量"),
        ("LJCL-C03-T03-K07", 2,
         "圆柱度误差同样按 Δ = (Mmax − Mmin)/2 计算，区别在于取各截面所有读数中的最大值作为被测工件的圆柱度误差。",
         "圆柱度误差同样按 Δ = (Mmax − Mmin)/2 计算，区别在于取各截面圆度误差值中的最大值作为被测工件的圆柱度误差。",
         "「所有读数中的最大值」把单个读数当成了误差值，与同任务 K03「取各截面误差中的最大值」自相矛盾"),
        ("LJCL-C03-T06-K02", 1,
         "根据被测对象的不同，圆跳动可分为径向圆跳动、轴向圆跳动、斜向圆跳动和给定方向的圆跳动。",
         "根据被测对象和测量方向的不同，圆跳动可分为径向圆跳动、轴向（端面）圆跳动、斜向圆跳动和给定角度的斜向圆跳动四类。",
         "GB/T 1182 的四类是径向、端面、斜向、斜向（给定角度的）。「在给定方向上测得的读数差」是圆跳动的**测量**定义，"
         "不是分类中的一类——把定义混成了分类项"),
        ("LJCL-C05-T03-K03", 1,
         "先根据梯形螺纹的公称直径查梯形螺纹基本尺寸数值表得到中径尺寸，例如公称直径 40 mm 的中径尺寸为 35.000 mm。",
         "先按梯形螺纹的公称直径和螺距查基本尺寸表得到中径，例如 Tr40×10 的中径为 35.000 mm，可按 d2 = d − 0.5P 验算。",
         "GB/T 5796.1：d2 = d − 0.5P。Tr40×10 → 35.000 成立，但 Tr40×7 的中径是 36.500。"
         "原句只给公称直径，学生会以为直径 40 的梯形螺纹中径恒为 35.000"),
    ]:
        lines.append(f"### {code}#{i}")
        lines.append("")
        lines.append(f"- 原：{old}")
        lines.append(f"- 改：{new}")
        lines.append(f"- 依据：{why}")
        lines.append("")

    lines.append(f"## 三、登记不改的 {cnt['diff']} 点（口径差异）")
    lines.append("")
    lines.append("这些点与现行国标确有距离，但改了会与课本/题库对不上，或本身就是标准间不一致——"
                 "**登记在此，防止以后被当成 bug 改回去**。明细见第四节备注列。")
    lines.append("")
    lines.append("## 四、逐点台账")
    lines.append("")
    lines.append("| 章 | 任务 | 编码 | 知识点 | 结论 | 备注 |")
    lines.append("|---|---|---|---|---|---|")
    for p, t, code, name, mark, note in rows:
        lines.append(f"| {p} | {t} | `{code}` | {name} | {mark} | {note} |")
    lines.append("")
    lines.append("## 五、复现")
    lines.append("")
    lines.append("```bash")
    lines.append('PY="C:/Users/Administrator/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/python/python.exe"')
    lines.append("")
    lines.append("# 导出全部条目（逐条通读用）")
    lines.append("$PY scripts/migrate/_dump_ljcl_entries.py")
    lines.append("")
    lines.append("# 本轮改动：预览 → 写回（原文逐字命中才动手，命中不了整体中止）")
    lines.append("$PY scripts/migrate/_fix_ljcl_pack2.py")
    lines.append("$PY scripts/migrate/_fix_ljcl_pack2.py --apply")
    lines.append("")
    lines.append("# 严格校验")
    lines.append('$PY scripts/check_knowledge_pack.py "docs/教材/零件测量-知识体系包.json" --course-code LJCL --strict')
    lines.append("")
    lines.append("# 生成本台账")
    lines.append("$PY scripts/migrate/_gen_ljcl_ledger.py")
    lines.append("```")
    lines.append("")
    lines.append("## 六、落库状态")
    lines.append("")
    lines.append("知识包已定稿（684 条，`--strict` 26 项全 PASS），**库里尚未同步**。"
                 "本轮只改正文、不增不删、不改节点名，所以库侧直接跑：")
    lines.append("")
    lines.append("```bash")
    lines.append("$PY scripts/migrate/sync_ljcl_entries.py            # 预览")
    lines.append("$PY scripts/migrate/sync_ljcl_entries.py --apply    # 写库")
    lines.append('$PY scripts/migrate/verify_knowledge_load.py --pack "docs/教材/零件测量-知识体系包.json" --org-id 1')
    lines.append("```")
    lines.append("")
    lines.append("★ 前提是 Docker 已起（`docker compose -f deploy/compose.local.yml up -d`）。"
                 "注意 sync 脚本的快照校验用的是**第一轮**的快照 `零件测量-校核前快照-20261108.json`；"
                 "本轮改动后库里仍是第一轮的文本，校验条件「库内正文 ∈ {快照原文, 包内新文}」把两轮都覆盖了，"
                 "可直接跑。")

    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"已生成 {OUT}")
    print(f"  🔧 已更正   {cnt['fix']}")
    print(f"  ⚠ 口径差异 {cnt['diff']}")
    print(f"  ⊘ 案例数据 {cnt['case']}")
    print(f"  ✅ 核实一致 {cnt['ok']}")
    print(f"  合计 {total} 点")
    return 0


if __name__ == "__main__":
    sys.exit(main())
