"""验收：AI 优化建议的**「全部采纳」**（2026-11-16）。

    <py3.12> scripts/verify_ingest_ai_adopt_all.py

**这一轮改了什么**

  AI 优化弹窗一次给四段建议（题干 / 选项 / 答案 / 解析），原来只能一段段点
  「采纳」。老师要点四下，而点第四下时已经记不清第一段长什么样。
  现在 footer 多一个「全部采纳（N 段）」。

  关键不在按钮，而在**原子性**：如果前端循环调单段 `ai/apply/`，第 2 段被
  保护判据拦下时第 1 段已经落库 —— 界面只能说「改了 1 段」，而老师点的是
  「全部采纳」，他没法从这句话推断该去核对哪一段。所以新增
  `ai/apply-all/`：一个事务内逐段调**同一个** `ai_rewrite.apply_suggestion()`，
  任何一段失败整批回滚。

**判据**

  A01 路由注册了 `items/<int:pk>/ai/apply-all/`
  A02 序列化器拒绝空 `segments`（不许当「全部」）
  A03 序列化器拒绝同一段重复采纳（两次台账无法复原「老师看到的是什么」）
  A04 段内带 `sub_no` 被拒（不静默忽略 —— 不报错就会改错题）
  A05 真接口：两段一起采纳 → 两段都写进 `raw_segment`，台账两条，状态 EDITED
  A06 真接口：第 2 段非法 → **400 且整批回滚**（第 1 段一个字都没改）
  A07 失败体指出是哪一段（`kind`），不是只说「不能采纳」
  A08 顶层 `sub_no` 生效：改的是小问，父题题干不动
  A09 前端 api 有 `applyAISuggestions` → `/ai/apply-all/`
  A10 「全部采纳」与逐段采纳**并存**（不按段数隐藏，两者不是互斥选项）
  A11 旧口径注释已清除（「不提供全部采纳」「一键全采」不得残留）
  A12 单段采纳入口仍在（加批量不等于删掉逐段）

★ 所有写操作都在 `transaction.atomic()` + `set_rollback(True)` 里做：
  自建的批次/题目**一定回滚**，不动活库数据。
★ 不调真模型：本脚本只测「写入口」，不需要任何 AI 调用。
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

import logging  # noqa: E402

logging.disable(logging.CRITICAL)

from django.db import connection, transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.ingest.models import IngestBatch, IngestItem  # noqa: E402
from apps.ingest.serializers import IngestAIApplyAllSerializer  # noqa: E402

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _raw(stem: str = "原题干") -> dict:
    return {
        "kind": "single", "qtype": "SINGLE_CHOICE",
        "stem_text": stem,
        "options": [
            {"label": "A", "content_text": "甲"},
            {"label": "B", "content_text": "乙"},
            {"label": "C", "content_text": "丙"},
            {"label": "D", "content_text": "丁"},
        ],
        "answer": {"value": "A"},
        "explanation": "",
    }


def part_serializer() -> None:
    """A02–A04：容器层的三条拒绝。"""
    print("\n【A02–A04 · 序列化器不会把危险默认值放进来】")
    s = IngestAIApplyAllSerializer(data={"segments": []})
    check("A02 空 segments 被拒（不许当「全部」）",
          not s.is_valid() and "segments" in (s.errors or {}),
          f"errors={dict(s.errors or {})}")

    s2 = IngestAIApplyAllSerializer(data={"segments": [
        {"kind": "stem", "text": "甲"},
        {"kind": "stem", "text": "乙"},
    ]})
    check("A03 同一段重复采纳被拒",
          not s2.is_valid(),
          f"errors={dict(s2.errors or {})}")

    s3 = IngestAIApplyAllSerializer(data={
        "sub_no": 1,
        "segments": [{"kind": "stem", "text": "甲", "sub_no": 1}],
    })
    check("A04 段内 sub_no 被拒（不静默忽略）",
          not s3.is_valid(),
          f"errors={dict(s3.errors or {})}")


def part_real_api() -> None:
    """A05–A08：真接口 + 真事务。"""
    print("\n【A05–A08 · 真接口：整批写 / 整批回滚 / 只改小问】")
    admin = (User.objects.filter(username="admin").first()
             or User.objects.filter(is_active=True).first())
    if admin is None:
        for k in ("A05", "A06", "A07", "A08"):
            check(k, False, "库里没有可用用户，无法跑接口用例")
        return

    client = APIClient()
    client.force_authenticate(user=admin)

    # ── A05 两段全部采纳 ──
    try:
        with transaction.atomic():
            batch = IngestBatch.objects.create(
                org_id=admin.org_id or 1, created_by=admin, source_type="PDF")
            item = IngestItem.objects.create(
                org_id=batch.org_id, batch=batch, seq=9101,
                raw_segment=_raw("原题干"), status="PENDING")

            r = client.post(f"/api/v1/ingest/items/{item.id}/ai/apply-all/", {
                "segments": [
                    {"kind": "stem", "text": "改写后的题干"},
                    {"kind": "explanation", "text": "这是补充的解析"},
                ],
            }, format="json")

            item.refresh_from_db()
            raw = item.raw_segment or {}
            ledger = raw.get("ai_applied") or {}
            check("A05 两段一次写入（题干 + 解析都在库里）",
                  r.status_code == 200
                  and raw.get("stem_text") == "改写后的题干"
                  and raw.get("explanation") == "这是补充的解析",
                  f"status={r.status_code} stem={raw.get('stem_text')!r} "
                  f"explain={raw.get('explanation')!r}")
            check("A05b 台账逐段各记一条（不是合并成一条）",
                  {"stem", "explanation"} <= set(ledger),
                  f"ledger keys={sorted(ledger)}")
            check("A05c 采纳后状态标 EDITED（重框不许静默覆盖）",
                  item.status == "EDITED", f"status={item.status}")

            # ── A06/A07 第 2 段非法 → 整批回滚 ──
            item2 = IngestItem.objects.create(
                org_id=batch.org_id, batch=batch, seq=9102,
                raw_segment=_raw("原始题干"), status="PENDING")
            r2 = client.post(f"/api/v1/ingest/items/{item2.id}/ai/apply-all/", {
                "segments": [
                    {"kind": "stem", "text": "这段本来会写进去"},
                    # ★ 已有答案且 `format_only` 不为真 → CODE_ANSWER_EXISTS
                    {"kind": "answer", "text": "B"},
                ],
            }, format="json")
            item2.refresh_from_db()
            raw2 = item2.raw_segment or {}
            check("A06 第 2 段被拦 → 整批回滚（第 1 段一个字没改）",
                  r2.status_code == 400
                  and raw2.get("stem_text") == "原始题干",
                  f"status={r2.status_code} stem={raw2.get('stem_text')!r}")
            body = str(getattr(r2, "data", "") or "")
            check("A07 失败体指出是哪一段（kind=answer）",
                  "answer" in body,
                  f"body={body[:160]}")

            # ── A08 顶层 sub_no：只改小问 ──
            seg = _raw("父题题干")
            seg["sub_questions"] = [{
                "stem_text": "小问原题干", "qtype": "SINGLE_CHOICE",
                "options": [{"label": "A", "content_text": "甲"}],
                "answer": {"value": "A"},
            }]
            item3 = IngestItem.objects.create(
                org_id=batch.org_id, batch=batch, seq=9103,
                raw_segment=seg, status="PENDING")
            r3 = client.post(f"/api/v1/ingest/items/{item3.id}/ai/apply-all/", {
                "sub_no": 1,
                "segments": [{"kind": "stem", "text": "小问改写后"}],
            }, format="json")
            item3.refresh_from_db()
            raw3 = item3.raw_segment or {}
            subs = raw3.get("sub_questions") or []
            sub_stem = (subs[0] or {}).get("stem_text") if subs else None
            check("A08 sub_no 改的是小问，父题题干不动",
                  r3.status_code == 200
                  and sub_stem == "小问改写后"
                  and raw3.get("stem_text") == "父题题干",
                  f"status={r3.status_code} sub={sub_stem!r} "
                  f"parent={raw3.get('stem_text')!r}")

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        check("接口用例未抛异常", False, f"{type(exc).__name__}: {exc}")


def part_frontend() -> None:
    """A09–A12：前端契约。"""
    print("\n【A09–A12 · 前端：入口、按钮、旧口径、逐段入口】")
    ts = read("web/src/api/ingest.ts")
    check("A09 前端有 applyAISuggestions → /ai/apply-all/",
          "export async function applyAISuggestions" in ts
          and "/ai/apply-all/" in ts,
          "api 层有批量采纳函数")

    imp = read("web/src/views/ImportView.vue")
    check("A10 「全部采纳」与逐段采纳**并存**（有可采纳段就在，不按段数隐藏）",
          "全部采纳（{{ adoptableSegs.length }} 段）" in imp
          and 'v-if="adoptableSegs.length"' in imp
          and 'v-if="canAdoptSeg(seg)"' in imp,
          "两个入口同时渲染")
    check("A11 旧口径注释已清除（不许留谎话）",
          "（不提供一键全采）" not in imp
          and "不提供「全部采纳」" not in imp,
          "没有「不提供全部采纳」的残留")
    check("A12 单段采纳入口仍在（加批量不等于删逐段）",
          "async function adoptSegment" in imp
          and "I.applyAISuggestion(" in imp,
          "逐段按钮与函数都在")


def main() -> int:
    print("=" * 64)
    print("AI 优化「全部采纳」验收 · 原子性 / 小问 / 前端契约")
    print("=" * 64)
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT current_database(), inet_server_port()")
            print("DB:", cur.fetchone())
    except Exception as exc:  # noqa: BLE001
        print(f"DB 连接失败：{type(exc).__name__}: {exc}")
        return 2

    part_serializer()
    print("-" * 64)
    part_real_api()
    print("-" * 64)
    part_frontend()
    print("=" * 64)
    ok = sum(1 for _n, o, _d in _results if o)
    bad = len(_results) - ok
    print(f"PASS {ok} / FAIL {bad}")
    for n, o, d in _results:
        if not o:
            print(f"  ✗ {n}  → {d}")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
