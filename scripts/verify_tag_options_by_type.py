"""错因标签收敛为四类 + 按题型排序的专项验证（2026-11-21）。

覆盖 T1–T10：
  T1 `ErrorTag` 可选四类恰好是「概念混淆 / 计算错误 / 规则遗忘 / 审题偏差」
  T2 系统专用的「空白未答」不在可选集里
  T3 计算题把「计算错误」排第一，简答题把「概念混淆」排第一
  T4 未知题型用默认顺序（概念混淆在前）
  T5 四类**一个都不少**（只排序不隐藏）
  T6 前三个标 recommended，第四个进「更多」
  T7 `valid_learning_tag` 拒绝「空白未答」（避免与系统自动计数重复）
  T8 `valid_learning_tag` 拒绝旧值（审题失误 / 单位缺失 / 公式记错）
  T9 存量 `error_tag_stat` 与 `deduction_reasons` 里没有旧值残留
  T10 迁移映射的口径与文档一致（单位缺失 → 规则遗忘，不是计算错误）

★ 连库自检：打印 host:port/name（漏 ZF_DB_PORT 会连到 5432 的同名库）。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".devdeps"))
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402

print("DB =", settings.DATABASES["default"]["HOST"],
      ":", settings.DATABASES["default"]["PORT"],
      "/", settings.DATABASES["default"]["NAME"])
with connection.cursor() as cur:
    cur.execute("select current_database()")
    print("server says:", cur.fetchone()[0])

passed = 0
failed: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"[OK] {name}")
    else:
        failed.append(name)
        print(f"[FAIL] {name}  {detail}")


from apps.analytics.models import ErrorTag, ErrorTagStat  # noqa: E402
from apps.grading.error_tags import valid_learning_tag  # noqa: E402
from apps.grading.models import ScoreResult  # noqa: E402
from apps.grading.services import (  # noqa: E402
    ErrorTagService,
    TYPE_TAG_ORDER,
)

FOUR = ["概念混淆", "计算错误", "规则遗忘", "审题偏差"]
OLD = ["审题失误", "单位缺失", "公式记错"]

# ── T1 / T2 可选集 ──
values = [v for v, _ in ErrorTag.learning_choices()]
check("T1 可选四类 = 概念混淆/计算错误/规则遗忘/审题偏差",
      values == FOUR, str(values))
check("T2 空白未答不在可选集里（系统自己算）",
      "空白未答" not in values, str(values))

# ── T3 / T4 / T5 / T6 排序与折叠 ──
calc = ErrorTagService.tag_options("CALCULATION")
check("T3a 计算题第一项是「计算错误」",
      calc and calc[0]["value"] == "计算错误",
      str([o["value"] for o in calc]))

short = ErrorTagService.tag_options("SHORT_ANSWER")
check("T3b 简答题第一项是「概念混淆」",
      short and short[0]["value"] == "概念混淆",
      str([o["value"] for o in short]))

unknown = ErrorTagService.tag_options("SOMETHING_NEW")
check("T4 未知题型退回默认顺序（概念混淆在前）",
      unknown and unknown[0]["value"] == "概念混淆",
      str([o["value"] for o in unknown]))

for qt in ("CALCULATION", "SHORT_ANSWER", "ANALYSIS", "FILL_BLANK",
           "ESSAY", "DRAWING", ""):
    got = {o["value"] for o in ErrorTagService.tag_options(qt)}
    if got != set(FOUR):
        check(f"T5 {qt or '(空)'} 四类一个不少", False, str(sorted(got)))
        break
else:
    check("T5 六种题型 + 空题型：四类一个不少（只排序不隐藏）", True)

rec = [o for o in calc if o["recommended"]]
check("T6 前三个 recommended、第四个不是",
      len(rec) == 3 and len(calc) == 4, f"{len(rec)}/{len(calc)}")

# ── T7 / T8 写入校验 ──
check("T7 valid_learning_tag 拒绝「空白未答」",
      not valid_learning_tag("空白未答"))
check("T7b valid_learning_tag 接受四类",
      all(valid_learning_tag(t) for t in FOUR))
check("T8 旧值一律不合法",
      not any(valid_learning_tag(t) for t in OLD))

# ── T9 存量残留 ──
left_stat = set(ErrorTagStat.objects.values_list("error_tag", flat=True)) \
    & set(OLD)
check("T9a error_tag_stat 无旧值残留", not left_stat, str(sorted(left_stat)))

bad_json: list[str] = []
for sr in (ScoreResult.objects.only("id", "deduction_reasons")
           .iterator(chunk_size=500)):
    for r in (sr.deduction_reasons or []):
        if isinstance(r, dict) and (
                r.get("tag") in OLD or r.get("tag_ai_original") in OLD):
            bad_json.append(str(sr.id))
            break
check("T9b score_result.deduction_reasons 无旧值残留",
      not bad_json, f"{len(bad_json)} 条，例：{bad_json[:5]}")

# ── T10 映射口径 ──
#: 直接读迁移里的常量，防止「文档说 A、迁移写 B」
import importlib.util  # noqa: E402

mpath = ROOT / "server/apps/analytics/migrations/0007_retag_four.py"
spec = importlib.util.spec_from_file_location("_retag", mpath)
assert spec and spec.loader
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
check("T10 迁移映射：审题失误→审题偏差、单位缺失→规则遗忘、公式记错→规则遗忘",
      mod.RENAME == {
          "审题失误": "审题偏差",
          "单位缺失": "规则遗忘",
          "公式记错": "规则遗忘",
      }, str(mod.RENAME))
check("T10b 映射目标全部落在新的五类里（含空白未答）",
      set(mod.RENAME.values()) <= mod.NEW_TAGS, str(mod.RENAME.values()))
check("T10c TYPE_TAG_ORDER 的键覆盖六种主观题/填空题",
      {"CALCULATION", "SHORT_ANSWER", "ANALYSIS", "FILL_BLANK",
       "ESSAY", "DRAWING"} == set(TYPE_TAG_ORDER.keys()),
      str(sorted(TYPE_TAG_ORDER)))

print(f"\n合计：{passed} 通过 / {len(failed)} 失败")
if failed:
    print("失败项：", "、".join(failed))
    sys.exit(1)
