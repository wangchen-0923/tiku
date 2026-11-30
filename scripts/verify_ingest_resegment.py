"""验收：单题重新框选（第六轮第 7 项 · Q-INGEST-RESEGMENT）。

    <py3.12> scripts/verify_ingest_resegment.py

**这个功能是什么**
    核对页上，老师发现某道题「切歪了」——题干吞了选项、选项空了、
    或者把两题并成了一题。以前只能整批重来或手工粘。
    现在可以对**这一道**重新框一块，让规则（或大模型）重判这块是什么。

**三条不变量（本脚本守的就是它们）**
  ① **出预览不写库**：采纳走既有的 `PATCH /ingest/items/{id}/`，
     判据只有一份实现。识别即写库会让一次手抖直接变成库里错一条。
  ② **AI 失败不许冒充成功**：失败时结果仍是规则结果，但 `ai.ok=false`
     且带 `AI_RESEGMENT_FAILED` 告警。静默降级 = 让老师以为 AI 看过了。
  ③ **多小问必须披露**：模型说这块有 N 个小问时，不许悄悄压成一问。

**判据**
  R01 路由已注册（`items/<id>/resegment/` 命中 IngestItemResegmentView）
  R02 新场景登记齐了：`AITask` / `routing.ALL_TASKS` / `PROMPT_SCENES` /
      `BASELINES` 四处都有 `resegment_question`，且 key 一致
  R03 引用豁免口径自洽：在 `CITATION_EXEMPT_TASKS` 里（它不查知识库）
  R04 库里有一条 ACTIVE 模板（seed 过），否则线上永远走硬编码兜底
  R05 关掉 AI 时 `ai_assist._call` **一次都不许被调用**（不花积分）
  R06 框内没字时不调 AI（拿空行表喂模型只会换回编造内容）
  R07 选项键名：模型给的 `content` → 输出 `text`（不是 `content_text`）。
      ★ V-78 的反向断言：这个转换漏了就是「四个选项全空、接口 200」。
  R08 多小问 → `RESEGMENT_MULTI_SUB`，且 `sub_question_count` 原样带出
  R09 不是题目（qtype=NONE）→ `RESEGMENT_NOT_QUESTION`
  R10 **AI 失败**：`ai.ok=false` + `AI_RESEGMENT_FAILED`，且**规则结果仍在**
      （`value` 非空）—— 不许把失败做成「什么都没返回」
  R11 四个告警码在前端文案表里都登记了（否则界面显示原始码）
  R12 视图的机构隔离判据是 `batch__org_id`，不是 item 上的字段
      （`IngestItem` 没有 org 字段，写错会 AttributeError —— 或更糟：
       查不到也不报错地返回空预览）

★ 本脚本**不调真模型**：`ai_assist._call` 全程被替换。
★ 不写库：只用 `SimpleNamespace` 造页与题，不碰活库行。
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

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

from apps.ai import prompt_baseline as PB  # noqa: E402
from apps.ai import prompts as PC  # noqa: E402
from apps.ai import routing as RT  # noqa: E402
from apps.ai.models import (  # noqa: E402
    AIPromptTemplate, AITask, PromptTemplateStatus,
)
from apps.ingest import ai_assist  # noqa: E402
from apps.ingest import resegment as RS  # noqa: E402

TASK = "resegment_question"

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


def skip(name: str, why: str) -> None:
    print(f"SKIP {name}  → {why}")


# ══════════════════════════════════════════════════════════════
#  造数据（不碰活库）
# ══════════════════════════════════════════════════════════════

#: 一页三行：题号+题干、两个选项行。坐标是页图 px（200dpi）。
LINES = [
    {"text": "41. 完成全剖左视图。（12 分）", "bbox": [100, 100, 900, 130]},
    {"text": "A. 主视图  B. 俯视图", "bbox": [100, 140, 900, 170]},
    {"text": "C. 左视图  D. 剖视图", "bbox": [100, 180, 900, 210]},
]
PAGE = SimpleNamespace(lines=LINES, width=1200.0, page_no=3)
ITEM = SimpleNamespace(id=900001)


class _CallSpy:
    """替换 `ai_assist._call`：记账 + 按需返回。"""

    def __init__(self, payload: dict | None = None):
        self.calls: list[dict] = []
        self.payload = payload
        self._orig = ai_assist._call  # noqa: SLF001

    def __enter__(self):
        def fake(**kw):
            self.calls.append(kw)
            if self.payload is None:
                return {"ok": False, "status": "MOCK_OFF", "error": "mock:未设定返回"}
            return dict(self.payload)

        ai_assist._call = fake  # type: ignore[assignment]  # noqa: SLF001
        return self

    def __exit__(self, *exc):
        ai_assist._call = self._orig  # type: ignore[assignment]  # noqa: SLF001
        return False


def _ai_ok(data: dict) -> dict:
    return {"ok": True, "data": data, "status": "SUCCESS",
            "prompt_source": "template", "prompt_version": 1,
            "model": "mock", "cost_yuan": 0.001}


# ══════════════════════════════════════════════════════════════
#  R01 路由
# ══════════════════════════════════════════════════════════════
from django.urls import resolve  # noqa: E402

try:
    m = resolve("/api/v1/ingest/items/1/resegment/")
    cls_name = getattr(getattr(m.func, "cls", None), "__name__", "")
    check("R01 路由已注册且指向新视图", cls_name == "IngestItemResegmentView",
          cls_name or "未命中（404）")
except Exception as exc:  # noqa: BLE001
    check("R01 路由已注册且指向新视图", False, f"{type(exc).__name__}: {exc}")


# ══════════════════════════════════════════════════════════════
#  R02 四处登记齐全
# ══════════════════════════════════════════════════════════════
enum_ok = TASK in {v for v, _ in AITask.choices}
all_ok = TASK in RT.ALL_TASKS
scene_ok = TASK in PC.PROMPT_SCENES
base_tasks = [b.get("task") for b in PB.BASELINES]
base_ok = TASK in base_tasks
base = next((b for b in PB.BASELINES if b.get("task") == TASK), {})
key_ok = base.get("key") == PC.scene_key(TASK)
check("R02 四处登记齐全（enum/ALL_TASKS/PROMPT_SCENES/BASELINES）",
      enum_ok and all_ok and scene_ok and base_ok,
      f"enum={enum_ok} all={all_ok} scenes={scene_ok} baselines={base_ok}")
check("R02b 基线 key 与 `scene_key(task)` 一致", key_ok,
      f"{base.get('key')} vs {PC.scene_key(TASK)}")
# ★ 顺序守卫：BASELINES 的顺序要与 PROMPT_SCENES 一致（有脚本按序比对）
seq_base = [t for t in base_tasks if t in PC.PROMPT_SCENES]
check("R02c BASELINES 与 PROMPT_SCENES 同序", seq_base == list(PC.PROMPT_SCENES),
      f"base={seq_base[:3]}… scenes={list(PC.PROMPT_SCENES)[:3]}…")


# ══════════════════════════════════════════════════════════════
#  R03 引用豁免口径自洽
# ══════════════════════════════════════════════════════════════
check("R03 在 CITATION_EXEMPT_TASKS 里（不查知识库）",
      TASK in RT.CITATION_EXEMPT_TASKS)
check("R03b 确实不注入知识库（top_k=0）",
      int((base.get("kb_injection") or {}).get("top_k") or 0) == 0,
      str(base.get("kb_injection")))
check("R03c 没挂术语表（要原样录入，不是统一用词）",
      not base.get("glossary"), str(list((base.get("glossary") or {}).keys())))


# ══════════════════════════════════════════════════════════════
#  R04 模板入库
# ══════════════════════════════════════════════════════════════
rows = AIPromptTemplate.objects.filter(
    task=TASK, status=PromptTemplateStatus.ACTIVE)
check("R04 库里有 ACTIVE 模板（否则永远走硬编码兜底）",
      rows.count() >= 1, f"命中 {rows.count()} 条")
if rows.exists():
    r0 = rows.first()
    check("R04b 模板的 system_prompt 与本条基线同源（不是别的场景）",
          "录入员" in (r0.system_prompt or "")
          and "只输出一道题" in (r0.system_prompt or ""),
          f"len={len(r0.system_prompt or '')}")


# ══════════════════════════════════════════════════════════════
#  R05 关掉 AI 时不调用模型
# ══════════════════════════════════════════════════════════════
RECT = [90.0, 90.0, 920.0, 220.0]
with _CallSpy(_ai_ok({"stem": "不该被调用", "qtype": "SINGLE_CHOICE",
                      "options": [], "sub_question_count": 0})) as spy:
    res_noai = RS.preview(org_id=1, teacher_id=1, item=ITEM, page=PAGE,
                          rect=RECT, use_ai=False)
check("R05 关掉 AI → 一次模型调用都没有", len(spy.calls) == 0,
      f"调用 {len(spy.calls)} 次")
check("R05b 关掉 AI → source=rules 且 ai.attempted=false",
      res_noai["source"] == "rules" and res_noai["ai"]["attempted"] is False,
      f"{res_noai['source']} / {res_noai['ai']}")
check("R05c 规则通道确实读到了三行",
      res_noai["line_count"] == 3, str(res_noai["line_count"]))


# ══════════════════════════════════════════════════════════════
#  R06 空框不烧钱
# ══════════════════════════════════════════════════════════════
EMPTY_RECT = [1000.0, 1000.0, 1100.0, 1100.0]
with _CallSpy(_ai_ok({"stem": "x", "qtype": "SINGLE_CHOICE",
                      "options": [], "sub_question_count": 0})) as spy2:
    res_empty = RS.preview(org_id=1, teacher_id=1, item=ITEM, page=PAGE,
                           rect=EMPTY_RECT, use_ai=True)
check("R06 框内没字 → 不调用模型", len(spy2.calls) == 0,
      f"调用 {len(spy2.calls)} 次")
check("R06b 空框要给 RESEGMENT_EMPTY 告警（明说框到空白处）",
      any("EMPTY" in w for w in (res_empty["warnings"] or [])),
      str(res_empty["warnings"]))


# ══════════════════════════════════════════════════════════════
#  R07 选项键名转换（V-78 反向断言）
# ══════════════════════════════════════════════════════════════
with _CallSpy(_ai_ok({
    "stem": "完成全剖左视图。",
    "printed_seq": 41,
    "qtype": "DRAWING",
    "options": [{"label": "A", "content": "主视图"},
                {"label": "B", "content": "俯视图"}],
    "answer": "略",
    "explanation": "",
    "score": "12",
    "sub_question_count": 1,
    "notes": "作图题",
})):
    res_ok = RS.preview(org_id=1, teacher_id=1, item=ITEM, page=PAGE,
                        rect=RECT, use_ai=True)
opts = res_ok["options"]
check("R07 选项键名转成 `text`（不是 `content_text`、也不是 `content`）",
      bool(opts) and all(set(o.keys()) == {"label", "text"} for o in opts),
      str(opts[:1]))
check("R07b 选项内容没丢（V-78 的失效模式是「接口 200、四个选项全空」）",
      [o["text"] for o in opts] == ["主视图", "俯视图"], str(opts))
check("R07c AI 成功时 source=ai", res_ok["source"] == "ai", res_ok["source"])
check("R07d 题干/答案/分值都落到同形字段",
      res_ok["value"] == "完成全剖左视图。"
      and res_ok["answer_text"] == "略" and res_ok["score"] == "12",
      f'{res_ok["value"]!r} / {res_ok["answer_text"]!r} / {res_ok["score"]!r}')


# ══════════════════════════════════════════════════════════════
#  R08 多小问披露
# ══════════════════════════════════════════════════════════════
with _CallSpy(_ai_ok({
    "stem": "如图 6-2-10 所示螺旋压力机……",
    "qtype": "ANALYSIS",
    "options": [],
    "sub_question_count": 3,
    "notes": "这块有 (1)(2)(3) 三个小问",
})):
    res_multi = RS.preview(org_id=1, teacher_id=1, item=ITEM, page=PAGE,
                           rect=RECT, use_ai=True)
check("R08 多小问 → RESEGMENT_MULTI_SUB 告警",
      RS.W_MULTI_SUB in (res_multi["warnings"] or []),
      str(res_multi["warnings"]))
check("R08b 小问个数原样带出（不压成 1）",
      res_multi["sub_question_count"] == 3, str(res_multi["sub_question_count"]))


# ══════════════════════════════════════════════════════════════
#  R09 不是题目
# ══════════════════════════════════════════════════════════════
with _CallSpy(_ai_ok({
    "stem": "", "qtype": "NONE", "options": [],
    "sub_question_count": 0, "notes": "这是页眉",
})):
    res_none = RS.preview(org_id=1, teacher_id=1, item=ITEM, page=PAGE,
                          rect=RECT, use_ai=True)
check("R09 qtype=NONE → RESEGMENT_NOT_QUESTION",
      RS.W_NOT_QUESTION in (res_none["warnings"] or []),
      str(res_none["warnings"]))


# ══════════════════════════════════════════════════════════════
#  R10 AI 失败不冒充成功
# ══════════════════════════════════════════════════════════════
with _CallSpy(None):  # 返回 ok=False
    res_fail = RS.preview(org_id=1, teacher_id=1, item=ITEM, page=PAGE,
                          rect=RECT, use_ai=True)
check("R10 AI 失败 → ai.ok=false 且 attempted=true",
      res_fail["ai"]["attempted"] is True and res_fail["ai"]["ok"] is False,
      str(res_fail["ai"]))
check("R10b AI 失败 → 带 AI_RESEGMENT_FAILED 告警", RS.W_AI_FAILED in (
    res_fail["warnings"] or []), str(res_fail["warnings"]))
check("R10c AI 失败 → 仍然是 source=rules（不标成 ai 结果）",
      res_fail["source"] == "rules", res_fail["source"])
check("R10d AI 失败 → **规则结果还在**（不是返回一片空）",
      bool(res_fail["value"]), repr(res_fail["value"])[:50])


# ══════════════════════════════════════════════════════════════
#  R11 告警码在前端有文案
# ══════════════════════════════════════════════════════════════
ts = (ROOT / "web/src/constants/ingestWarnings.ts").read_text(encoding="utf-8")
codes = [RS.W_EMPTY, RS.W_MULTI_SUB, RS.W_NOT_QUESTION, RS.W_AI_FAILED]
missing = [c for c in codes if c not in ts]
check("R11 四个告警码都在前端文案表里", not missing, str(missing))


# ══════════════════════════════════════════════════════════════
#  R16–R18「原题预览」的 AI 增强识别必须与面板显示同一块
#
#  ★ 2026-11-16 用户反馈：原题预览里的「AI 增强识别」效果不如重新切题里的
#    「AI 辅助」。两者调同一个后端函数、同一份 prompt，差别只在 `rect`：
#    浮窗传的是 `it.bbox_px`（这道题**首行**，实测高 33px），而面板上显示的
#    是 `extentOf()` 扩出来的整块（选择题实测 1405×366）。
#    实测同一道题：首行框 → 题干只认到第二行、0 个选项；
#    面板框 → 题干完整、A~D 四个选项都在。
# ══════════════════════════════════════════════════════════════

def _strip_src(s: str) -> str:
    """剥掉注释与 docstring 再扫源码。

    ★ 本项目已被「判据红在自己写的反例注释上」坑过三次（PITFALLS 有记）：
      `// 不要写成 rect: it.bbox_px` 这样的说明会让反向断言当场误报。
    ★ 前端是 `//` 与 `/* */`，后端是 `#` —— 只剥一种必然漏，
      漏掉的那一种恰好会出现在「反例说明」里。
    """
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S)
    s = re.sub(r'"""[^"]*"""', "", s, flags=re.S)
    s = re.sub(r"'''[^']*'''", "", s, flags=re.S)
    out = []
    for ln in s.splitlines():
        # 整行 `//` 注释（含缩进）：这是前端写反例说明最常见的位置
        if ln.strip().startswith("//"):
            out.append("")
            continue
        out.append(ln.split("#", 1)[0])
    return "\n".join(out)


panel = (ROOT / "web/src/components/ingest/OriginPreviewPanel.vue").read_text(
    encoding="utf-8")
pcode = _strip_src(panel)
view = (ROOT / "web/src/views/ImportView.vue").read_text(encoding="utf-8")

m_run = re.search(r"async function runAi\(\).*?\n\}", pcode, re.S)
run_body = m_run.group(0) if m_run else ""
check("R16a 找得到 `runAi()`（浮窗的 AI 增强识别入口）", bool(run_body),
      "函数改名了？判据要跟着改，别让它静默变空")
check("R16b 增强识别传的是 `shownRect`（面板显示的那一块）",
      "shownRect.value" in run_body,
      run_body[:120].replace("\n", " "))
check("R16c 增强识别**不再**传 `it.bbox_px`（那是首行，只有 30 多 px 高）",
      "bbox_px" not in run_body,
      "传首行 = 模型只看得到一条横线，选项全丢")

m_crop = re.search(r"async function loadCrop\(\).*?\n\}", pcode, re.S)
crop_body = m_crop.group(0) if m_crop else ""
check("R17a 裁剪与识别用**同一组**变量（`clip.rect` 解构出来的 x/y/right/bottom）",
      "shownRect.value = [x, y, right, bottom]" in crop_body,
      "两块区域分别算过 → 迟早漂成两回事")
check("R17b 没裁好时清空 `shownRect`（不许拿上一题的框去识别这一道）",
      "shownRect.value = null" in crop_body,
      "切题后重算失败仍可点 = 识别的是上一题的图")
check("R17c 按钮的可用条件是 `canRunAi`（有位置 **且** 已裁好）",
      ':disabled="!canRunAi"' in panel,
      "只看 canPreview 时，图还没裁好就能点，发出去的是空/旧区域")

# 两个入口的课程上下文必须同源（一处传一处不传 → 效果差异被误读成按钮不好用）
check("R18a ImportView 给浮窗传了 `course-name`",
      bool(re.search(r"<OriginPreviewPanel[\s\S]*?:course-name=", view)))
check("R18b ImportView 给重新切题弹窗也传了同一个 `course-name`",
      bool(re.search(r"<ResegmentDialog[\s\S]*?:course-name=", view)))
check("R18c 两处传的是同一个 computed（`scopeCourseLabel`）",
      view.count(':course-name="scopeCourseLabel"') >= 2,
      f"出现 {view.count(':course-name=\"scopeCourseLabel\"')} 处")
check("R18d 浮窗把 `courseName` 真的发给后端（不是只声明了 prop）",
      "courseName: props.courseName" in pcode)


# ══════════════════════════════════════════════════════════════
#  R12 机构隔离判据
# ══════════════════════════════════════════════════════════════
src = (ROOT / "server/apps/ingest/views.py").read_text(encoding="utf-8")
m_view = re.search(
    r"class IngestItemResegmentView.*?(?=\nclass )", src, re.S)
body = m_view.group(0) if m_view else ""
check("R12 视图按 `batch__org_id` 收口（IngestItem 上没有 org 字段）",
      "batch__org_id=org_id" in body,
      "" if "batch__org_id=org_id" in body else "未找到该过滤条件")
check("R12b 视图不是公开接口（要老师身份）",
      "IsTeacherAccount" in body, "")


# ══════════════════════════════════════════════════════════════
#  R13~R15 走真实 HTTP 路径（序列化器 → 视图 → 服务）
# ══════════════════════════════════════════════════════════════
#
# ★ 全程在一个**必定回滚**的事务里，用户自建、不外借活库账号。
# ★ 只读：本接口不写库，所以断的是「形状」，不是内容。
from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.ingest.models import IngestItem, IngestPage  # noqa: E402

URL = "/api/v1/ingest/items/{}/resegment/"

page = (IngestPage.objects.filter(batch__org_id=1)
        .exclude(lines=[]).order_by("id").first())
if page is None:
    skip("R13 真实 HTTP 路径", "库里没有带行表的页（老批次），无法构造只读请求")
else:
    item = IngestItem.objects.filter(batch_id=page.batch_id).order_by("id").first()
    if item is None:
        skip("R13 真实 HTTP 路径", "该批次没有题")
    else:
        with transaction.atomic():
            u = User(username="verify_reseg_tmp",
                     org_id=item.batch.org_id, role=Role.TEACHER)
            u.set_password("verify-tmp-pw")
            u.save()
            cli = APIClient()
            cli.force_authenticate(user=u)

            body = {"page": page.page_no,
                    # ★ 用一个大框把所有行圈进来：页的 width/height 可能是 0
                    #   （实测 page 3 就是 0），拿它算框会框到空白处，
                    #   那样失败原因是「框错了」而不是「接口坏了」。
                    "rect": [0, 0, 100000, 100000],
                    "use_ai": False}
            r = cli.post(URL.format(item.id), body, format="json")
            ok_shape = False
            data = {}
            if r.status_code == 200:
                data = (r.json() or {}).get("data") or {}
                ok_shape = all(k in data for k in (
                    "field", "bbox", "value", "options", "warnings",
                    "line_count", "source", "ai", "sub_question_count"))
            check("R13 真实 HTTP：200 且字段齐全", ok_shape,
                  f"HTTP {r.status_code} keys={sorted(data)[:6]}…")
            check("R13b 未开 AI 时 source=rules（默认不花钱）",
                  data.get("source") == "rules", str(data.get("source")))
            check("R13c 框住全页时确实读到了行",
                  int(data.get("line_count") or 0) > 0,
                  str(data.get("line_count")))

            bad = cli.post(URL.format(item.id),
                           {"page": page.page_no, "rect": [100, 100, 50, 50],
                            "use_ai": False}, format="json")
            check("R14 反向框（右下角小于左上角）→ 400",
                  bad.status_code == 400, f"HTTP {bad.status_code}")

            miss = cli.post(URL.format(10 ** 9), body, format="json")
            check("R15 不存在的题 → 404（不是 200 空预览）",
                  miss.status_code == 404, f"HTTP {miss.status_code}")

            # 回滚：临时账号与任何写入都不留在库里
            transaction.set_rollback(True)


# ══════════════════════════════════════════════════════════════
print()
print("=" * 46)
ok_n = sum(1 for _, ok, _ in _results if ok)
bad = [n for n, ok, _ in _results if not ok]
print(f"PASS {ok_n} / FAIL {len(bad)}")
if bad:
    print("失败项：")
    for n in bad:
        print(f"  - {n}")
sys.exit(0 if not bad else 1)
