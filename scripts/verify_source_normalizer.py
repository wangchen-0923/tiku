"""原文整理层 · 无外网回归（2026-12-05）。

★ 不调用真实模型：monkeypatch 编排器，验证
  · 分片不超过上限、标题不丢；
  · 多片结果按顺序拼接；
  · 任一片失败必须抛错（不许静默回退原文）。
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")
os.environ.setdefault("ZF_DB_PORT", "15433")

import django

django.setup()

from apps.ai.orchestrator import AIOrchestrator  # noqa: E402
from apps.knowledge.source_normalizer import (  # noqa: E402
    MAX_PART_CHARS,
    normalize_text,
    split_for_normalize,
)

PASS = FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  OK", name)
    else:
        FAIL += 1
        print("  ✗ FAIL", name, detail)


class _FakeResult:
    ok = True
    status = "SUCCESS"
    call_log_id = 1
    error_message = ""
    usage = SimpleNamespace(input_tokens=10, output_tokens=5)

    def __init__(self, text: str):
        self._text = text

    def restored_data(self, mapping):
        return {"cleaned_text": self._text, "changes": [], "warnings": []}


def main() -> int:
    raw = "# 第一章 金属材料\n页眉：机械基础\n\n强度是材料抵抗变形和断裂的能力。\n"
    parts = split_for_normalize(raw, max_chars=30)
    check("分片数 > 1（确实触发切分）", len(parts) > 1, str(len(parts)))
    check("每片不超过上限", all(len(p) <= 30 for p in parts),
          str([len(p) for p in parts]))
    check("标题行仍保留在分片里",
          any(p.lstrip().startswith("# 第一章") for p in parts),
          str(parts))

    original = AIOrchestrator.invoke
    seen: list[int] = []

    def fake_invoke(req, ctx=None):
        seen.append(int(req.payload.data["part_no"]))
        body = str(req.payload.data["content_text"])
        return _FakeResult(body.replace("页眉：机械基础\n", ""))

    AIOrchestrator.invoke = staticmethod(fake_invoke)
    try:
        out = normalize_text(org_id=1, text=raw, title="t")
    finally:
        AIOrchestrator.invoke = original
    check("按片调用，序号连续", seen == list(range(1, len(seen) + 1)), str(seen))
    check("拼接结果不含页眉", "页眉" not in out["text"], out["text"][:80])
    check("拼接结果保留正文", "强度是材料" in out["text"], out["text"][:80])

    # 失败必须抛错
    original = AIOrchestrator.invoke

    def bad_invoke(req, ctx=None):
        r = _FakeResult("")
        r.ok = False
        r.status = "FAILED"
        return r

    AIOrchestrator.invoke = staticmethod(bad_invoke)
    try:
        raised = False
        try:
            normalize_text(org_id=1, text="一段原文")
        except RuntimeError:
            raised = True
        check("分片失败必须抛错，不静默回退", raised)
    finally:
        AIOrchestrator.invoke = original

    print(f"\nPASS {PASS} / FAIL {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
