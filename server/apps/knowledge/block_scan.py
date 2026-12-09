# -*- coding: utf-8 -*-
r"""原文块的**质量体检**（纯函数，零 ORM、零外部依赖）。

为什么单独一个模块
------------------
体检结果（`quality_grade / quality_defects / quality_anchors`）原先只由
`scripts/kb_rebuild_phase1.py` 在重建两册教材时算过一次并回填 —— 也就是说
**只有这两份资料有档案，日后老师新上传的资料一律是默认 A 级、零缺陷**。
而块质量档案的消费者是「引文校验」（`block_quality.hit_dirty_span`）与
「块质量总览」界面：没有档案就等于「这个块永远可信」，闸门形同虚设。

所以把判据下沉到这里，由 `library_service.extract_and_chunk()` 在**建块时**
就调用，脚本与本模块共用同一套判据（脚本已改为 import 本模块，见
`kb_rebuild_phase1.quality_of`）。

判据的三条边界（都是踩过的坑，别随手改）
----------------------------------------
1. **`NOISE` 必须是「孤立」数字串**：`(?<![\d.])\d{6,}(?![\d.])`。
   机械教材里 `29.530588日`（朔望月长度）是真数值，旧判据把小数尾巴
   `530588` 判成噪声，误伤整块。
2. **表格块豁免 `NOISE`**：国标附表的尺寸列是 `112 132 152 172…`，
   按 `\d{6,}` 会把整张附表判废。
3. **`TAIL` 只记录、不降级**：教材的块尾常是图注（`图3-38胀紧连接原理`）、
   表格单元格、公式（`ES=Lmax-Les=/max-l`）——本来就不以句号结尾。
   实测两册 355 个 TAIL 里 194 个是图注。它零宽、不参与污染占比，
   若用它降级会让 30% 的块变成 B，而引文比对其实一点不受影响。
"""
from __future__ import annotations

import re
from typing import Any

#: 页眉残留：`009任务一分析…` / `任务三拆装…——润滑与密封`
DEF_HEADER = re.compile(
    r"\d{2,3}任务[一二三四五六七八九十]|任务[一二三四五六七八九十][^\n]{2,40}——"
)
#: 孤立超长数字串（见模块注释第 1 条）
DEF_NOISE = re.compile(r"(?<![\d.])\d{6,}(?![\d.])")
#: 版权页 / 出版信息 / 防伪说明（不承载知识，却能被"引用"出 ISBN、举报电话）
DEF_PUBLISH = re.compile(
    r"(?:反盗版举报|防伪查询|郑重声明|图书在版编目|ISBN\s*97[89]"
    r"|学习卡账号|读者意见反馈|版权所有|邮政编码\s*\d{6})"
)
#: 结构性废块（整块不是知识正文）
DEF_BOILER = re.compile(r"^\s*任务小结[\s\S]{0,40}通过本任务的学习")
DEF_PAGENO = re.compile(r"^\s*[\d\s]{2,}$")
#: 专业锚点：牌号 / 标准号 / 公差等级 / 硬度标尺
DEF_ANCHOR = re.compile(
    r"(?:HT\d{3}|QT\d{3}|Q\d{3}[A-Z]?|\d{2}Cr[A-Za-z]*|GCr\d{2}|IT\d{1,2}"
    r"|HRC\d{1,2}|HBW?[\d.]{1,5}|GB/?T?\s*\d{3,5})"
)
#: 数值 + 单位
DEF_NUMUNIT = re.compile(
    r"\d+(?:\.\d+)?\s*(?:mm|MPa|℃|%|HRC|HBW|kN|N·m|r/min|m/s|μm|um|°|h|min|s)"
)
#: 句末收尾
PUNCT_END = re.compile(r"[。！？；：）”\"】]$")
#: 表格特征（含被 OCR 拉平的：`附表2…（摘自GB/T11544—2012)`）
TABLE_HINT = re.compile(r"(?:附?表\s*\d|摘自\s*GB/?T?\s*\d)")

#: 会把块降为 B 的「真实污染带」（区间非空）
SPAN_CODES = frozenset({"HEADER", "NOISE", "PUBLISH_TAIL"})
#: 直接判 C 的硬缺陷
HARD_CODES = frozenset({"EMPTY", "BOILER", "PAGENO", "PUBLISH"})
#: 污染占比超过它就判 C
MAX_DIRTY_RATIO = 0.10


def is_table_block(text: str) -> bool:
    """判断是否为表格块（用于豁免 NOISE 判据）。"""
    t = (text or "").strip()
    return ("|" in t) or bool(TABLE_HINT.search(t))


def scan_block(text: str) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """体检一个块的正文。

    返回 `(grade, defects, anchors)`：

    * `grade`：`A` 可作引文基准 / `B` 可引用但校验失败不归罪模型 / `C` 不作裁判
    * `defects`：`[{code, start, end, text}]`，**必须带区间**——
      下游按「引文是否落在污染带内」判定，块级一刀切会连带废掉干净正文
    * `anchors`：`[{kind, value}]`，供生成侧做「事实锚点必须有出处」
    """
    text = text or ""
    if not text.strip():
        return "C", [{"code": "EMPTY", "start": 0, "end": 0, "text": ""}], []

    defects: list[dict[str, Any]] = []

    if DEF_BOILER.search(text):
        defects.append({"code": "BOILER", "start": 0, "end": min(len(text), 40),
                        "text": text[:40]})
    if DEF_PAGENO.match(text):
        defects.append({"code": "PAGENO", "start": 0, "end": len(text),
                        "text": text[:20]})

    for m in DEF_HEADER.finditer(text):
        defects.append({"code": "HEADER", "start": m.start(), "end": m.end(),
                        "text": m.group(0)[:40]})

    # 表格块豁免噪声判据（国标附表的尺寸列会被误判成噪声）
    if not is_table_block(text):
        for m in DEF_NOISE.finditer(text):
            defects.append({"code": "NOISE", "start": m.start(), "end": m.end(),
                            "text": m.group(0)[:20]})

    m_pub = DEF_PUBLISH.search(text)
    if m_pub:
        # 位置决定处置：块首=这块就是版权页（C）；块尾=混入（只作污染带降 B）
        code = "PUBLISH" if m_pub.start() < 200 else "PUBLISH_TAIL"
        defects.append({"code": code, "start": m_pub.start(), "end": m_pub.end(),
                        "text": m_pub.group(0)[:20]})

    if (not PUNCT_END.search(text.strip()) and len(text) > 60
            and not text.rstrip().endswith("|")):
        # 零宽点：它是「边界标记」不是污染带（见模块注释第 3 条）
        defects.append({"code": "TAIL", "start": len(text), "end": len(text),
                        "text": ""})

    anchors = [{"kind": "专业锚点", "value": v}
               for v in dict.fromkeys(DEF_ANCHOR.findall(text))]
    anchors += [{"kind": "数值单位", "value": v.strip()}
                for v in dict.fromkeys(DEF_NUMUNIT.findall(text))]

    return grade_of(defects, text), defects, anchors


def grade_of(defects: list[dict[str, Any]], text: str) -> str:
    """由缺陷带推导块级分级（块级只是给界面看的派生值）。"""
    if any(d.get("code") in HARD_CODES for d in defects):
        return "C"
    covered = sum(
        (d.get("end") or 0) - (d.get("start") or 0)
        for d in defects if d.get("code") in SPAN_CODES
    )
    ratio = covered / max(len(text or ""), 1)
    if ratio > MAX_DIRTY_RATIO:
        return "C"
    has_span = any(
        d.get("code") in SPAN_CODES and (d.get("end") or 0) > (d.get("start") or 0)
        for d in defects
    )
    return "B" if has_span else "A"
