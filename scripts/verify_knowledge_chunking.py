"""验收：知识资料切块（纯函数，不连库、不调 AI）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    <py3.12> scripts/verify_knowledge_chunking.py

判据：
  C1 纯标题块（正文就是标题本身）不单独成块
  C2 同一父级下的小节合并到 ≤ BLOCK_TARGET_CHARS，减少低信息块
  C3 不跨父级合并（任务一 / 任务二 不硬拼）
  C4 父块有正文时不吸收子块（保留子标题的可引用定位）
  C5 没有空块、没有超过 MAX_SECTION_CHARS 的块
  C6 44 块级的碎片资料能降到 ≤ 20 块（doc 63 实测 14）
  C7 空文本 / 纯空白返回空列表
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from apps.knowledge.import_service import (  # noqa: E402
    BLOCK_TARGET_CHARS,
    MAX_SECTION_CHARS,
    _is_heading_only,
    split_document,
)

PASS = 0
FAIL = 0


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK {label}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {label}" + (f"  —— {detail}" if detail else ""))


def main() -> int:
    print("【C1 · 纯标题块不单独成块】")
    text = (
        "# 任务一\n"
        "## 一、标准与标准化\n"
        "### 1. 标准\n"
        "定义：标准是技术依据。\n"
        "### 2. 标准化\n"
        "定义：规定统一的技术标准。\n"
    )
    secs = split_document(text)
    check("C1 无纯标题块", all(not _is_heading_only(s) for s in secs),
          f"blocks={len(secs)}")
    check("C1 标题不会只剩标题文字",
          all(len(s.text.strip()) > len(s.heading_path.split(' / ')[-1]) for s in secs))

    print("\n【C2 · 同父级小节合并】")
    # 两个兄弟小节：合并后应只有 1 块，path 指向共同父级
    check("C2 1. 标准 + 2. 标准化 合并为 1 块", len(secs) == 1,
          f"blocks={len(secs)} chars={[s.chars for s in secs]}")
    if secs:
        check("C2 合并块 path 是共同父级",
              secs[0].heading_path.endswith("一、标准与标准化"),
              secs[0].heading_path)
        check("C2 合并块 ≤ 目标", secs[0].chars <= BLOCK_TARGET_CHARS,
              f"chars={secs[0].chars}")

    print("\n【C3 · 不跨父级合并】")
    two_tasks = (
        "# 任务一\n"
        "## 一、A\n"
        "### 1. a1\n"
        "aaaa1\n"
        "### 2. a2\n"
        "aaaa2\n"
        "# 任务二\n"
        "## 一、B\n"
        "### 1. b1\n"
        "bbbb1\n"
    )
    t = split_document(two_tasks)
    check("C3 任务一 / 任务二 分成两块", len(t) == 2, f"blocks={len(t)}")
    check("C3 两块 path 分别指向任务一 / 任务二",
          t[0].heading_path.startswith("任务一")
          and t[1].heading_path.startswith("任务二"),
          f"{[s.heading_path for s in t]}")

    print("\n【C4 · 父块有正文不吸收子块】")
    parent_child = (
        "# 第一章\n"
        "这一章是总述。\n"
        "## 1.1 强度\n"
        "强度是抵抗断裂的能力。\n"
    )
    pc = split_document(parent_child)
    check("C4 父 / 子各成一块", len(pc) == 2, f"blocks={len(pc)}")
    check("C4 子块 path 保留 1.1",
          any(s.heading_path.endswith("1.1 强度") for s in pc),
          f"{[s.heading_path for s in pc]}")

    print("\n【C5 · 无空块 / 无超长块】")
    all_secs = secs + t + pc
    check("C5 无空块", all(s.text.strip() for s in all_secs))
    check("C5 无超过 MAX_SECTION_CHARS 的块",
          all(s.chars <= MAX_SECTION_CHARS for s in all_secs),
          f"max={max((s.chars for s in all_secs), default=0)}")
    check("C5 每组 index 从 1 连续",
          all(all(s.index == i for i, s in enumerate(lst, 1))
              for lst in (secs, t, pc)))

    print("\n【C6 · 碎片资料降块数（模拟 doc 63 的 44 块结构）】")
    parts = []
    for task in range(1, 6):
        parts.append(f"# 任务{task}")
        for sec in range(1, 4):
            parts.append(f"## {sec}、小节{sec}")
            parts.append("### 1. 知识点一")
            parts.append(f"任务{task}小节{sec}知识点一正文。" * 8)
            parts.append("### 2. 知识点二")
            parts.append(f"任务{task}小节{sec}知识点二正文。" * 8)
    frag = split_document("\n".join(parts))
    check("C6 原始结构 ≥ 30 个标题块", len(parts) >= 30, f"lines={len(parts)}")
    check("C6 合并后 ≤ 20 块", len(frag) <= 20, f"blocks={len(frag)}")
    check("C6 无纯标题块", all(not _is_heading_only(s) for s in frag))
    check("C6 块平均字数 ≥ 150",
          sum(s.chars for s in frag) / max(1, len(frag)) >= 150,
          f"avg={sum(s.chars for s in frag) / max(1, len(frag)):.0f}")

    print("\n【C7 · 空文本】")
    check("C7 空串返回 []", split_document("") == [])
    check("C7 纯空白返回 []", split_document(" \n\n\t ") == [])

    print("\n" + "=" * 60)
    print(f"切块: PASS {PASS} / FAIL {FAIL}")
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
