"""中职专业课定位 · 提示词按课程专业自适应回归。

验三件事：

  ① 对外定位文案已从「中职机械制造技术」扩为「中职专业课」
     （首页 / 登录 / 标题 / README）。
  ② 提示词基线与其它硬编码提示词里**不再有机械专属例句与术语表**；
     术语表是通用的，例句走 `{{major_*}}` 占位符。
  ③ 运行时按「选中课程 → 所属专业 → 专业档案」注入：
     机械课程拿到机械术语，电商课程拿到电商术语且不混入机械术语，
     未收录专业回落通用档案但保留课程名，旧模板里的机械术语也会被覆盖。

跑法（不依赖 PostgreSQL，用临时 sqlite 做 Django 初始化）::

    python scripts/verify_major_aware_prompts.py
"""

from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.join(ROOT, ".devdeps"))
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_DB_ENGINE"] = "sqlite"
os.environ["ZF_CACHE"] = "locmem"

import django  # noqa: E402

django.setup()

from types import SimpleNamespace  # noqa: E402

from apps.ai import prompt_baseline as B  # noqa: E402
from apps.ai import prompts as P  # noqa: E402
from apps.ai.major_profiles import (  # noqa: E402
    GENERAL_GLOSSARY,
    GENERAL_PROFILE,
    PROFILES,
    match_profile,
    resolve_course_context,
)

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {label}")
    else:
        FAIL += 1
        FAILED.append(label)
        print(f"  FAIL  {label}  {detail}")


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


print("verify_major_aware_prompts · 定位文案 + 提示词专业自适应")

# ══════════════════════════════════════════════════════════
print("\n== 一、定位文案：中职机械专业 → 中职专业课 ==")

from django.test import RequestFactory  # noqa: E402
from apps.common.views import homepage  # noqa: E402

req = RequestFactory().get("/")
resp = homepage(req)
html = resp.content.decode("utf-8")
check("首页 subtitle 已改为「专业课题库与精准作业系统」",
      "专业课题库与精准作业系统" in html and "机械制造技术" not in html,
      f"len={len(html)}")

index_html = _read("web/index.html")
check("index.html 标题已扩为「中职专业课」",
      "中职专业课题库与精准作业" in index_html and "中职机械制造技术" not in index_html)

login_vue = _read("web/src/views/LoginView.vue")
check("登录页主标题已扩为「中职专业课」",
      "中职专业课" in login_vue and "机械制造技术" not in login_vue)
check("登录页标语不再写死「机械制图配图 / GB/T 公差公式」",
      "专业课配图识别" in login_vue and "机械制图配图" not in login_vue
      and "GB/T 公差公式" not in login_vue)

router_ts = _read("web/src/router/index.ts")
check("默认页面标题不再限定机械专业",
      "中职专业课题库与精准作业" in router_ts
      and "中职机械制造技术" not in router_ts)

app_vue = _read("web/src/App.vue")
check("顶栏品牌副标题不再限定机械专业",
      "中职专业课" in app_vue and "中职机械制造技术" not in app_vue)

readme = _read("README.md")
check("README 标题不再限定机械专业",
      "中职专业课题库与精准作业平台" in readme
      and "中职机械制造技术题库" not in readme)

# ══════════════════════════════════════════════════════════
print("\n== 二、提示词基线：去机械化 + 通用兜底术语表 ==")

BANNED = (
    "屈服强度", "屈服极限", "抗拉强度", "抗弯强度",
    "剖视图", "断面图", "三视图", "尺寸公差",
    "齿轮传动", "抗拉公式", "45 钢", "IT7", "M14×1.5",
    "一张机械图", "轴的直径", "该零件比例", "主视图",
)
hits: list[tuple[str, str]] = []
for item in B.BASELINES:
    body = f"{item['system_prompt']}\n{item['user_prompt']}"
    for word in BANNED:
        if word in body:
            hits.append((item["task"], word))
check("33 个基线提示词正文不含机械专属例句/术语", not hits, str(hits[:8]))

EXEMPT = {
    "proofread_ocr", "polish_stem_style", "optimize_explanation",
    "resegment_question", "resegment_vision", "format_fields",
}
bad_gloss = [
    item["task"] for item in B.BASELINES
    if item["task"] not in EXEMPT and item["glossary"] != GENERAL_GLOSSARY
]
check("非豁免场景的兜底 glossary 全是通用规范（不再挂机械术语表）",
      not bad_gloss, str(bad_gloss[:5]))
check("通用术语表每条都带说明且 >= 10 字",
      all(len(v) >= 10 for v in GENERAL_GLOSSARY.values()),
      str(GENERAL_GLOSSARY))
check("豁免场景 glossary 为空（口径未放松）",
      all(not item["glossary"] for item in B.BASELINES
          if item["task"] in EXEMPT))

major_vars = {
    "major_name", "major_domain",
    "major_trap_examples", "major_misconception_examples",
    "major_equiv_examples", "major_term_examples", "major_topic_example",
}
placeholders: set[str] = set()
import re  # noqa: E402

for item in B.BASELINES:
    for m in re.finditer(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)", item["system_prompt"] + item["user_prompt"]):
        name = m.group(1)
        if name.startswith("major_"):
            placeholders.add(name)
check("基线里用到的 major_* 占位符都已登记在 BUILTIN_VARS",
      placeholders and placeholders <= set(P.BUILTIN_VARS),
      f"used={sorted(placeholders)}")

# 其它硬编码提示词模块不再把学段钉死在某一个专业
for rel, label in (
    ("server/apps/ingest/ai_solver.py", "ai_solver"),
    ("server/apps/ingest/vision_parser.py", "vision_parser"),
    ("server/apps/questionbank/studio_tools.py", "studio_tools"),
):
    src = _read(rel)
    check(f"{label} 提示词不再写死机械专业",
          "你是机械" not in src and "机械制图配图归属裁判" not in src
          and "机械/电工/通用学科" not in src and "涵盖机械制图" not in src)

# ══════════════════════════════════════════════════════════
print("\n== 三、专业档案匹配：选中专业决定术语表 ==")

cases = [
    ("机械制造技术", "mechanical"),
    ("机械基础", "mechanical"),
    ("JXJC", "mechanical"),
    ("电子技术应用", "electrical"),
    ("电工电子", "electrical"),
    ("汽车运用与维修", "automotive"),
    ("计算机应用", "computer"),
    ("会计事务", "accounting"),
    ("电子商务", "ecommerce"),
    ("建筑工程施工", "construction"),
]
for text, want in cases:
    prof, matched = match_profile(text)
    check(f"「{text}」→ {want}", prof.key == want and matched,
          f"got={prof.key} matched={matched}")

prof, matched = match_profile("旅游服务与管理")
check("未收录专业（旅游服务与管理）回落通用档案 rather than 硬套机械",
      prof.key == "general" and matched is False, f"got={prof.key}")

cc_mech = resolve_course_context(major_name="机械制造技术")
check("显式专业解析：机械制造技术 → 机械术语表",
      cc_mech.profile.key == "mechanical"
      and cc_mech.prompt_vars()["glossary"].get("屈服强度"))

cc_elec = resolve_course_context(major_name="电子技术应用")
check("显式专业解析：电子技术应用 → 电子电气术语表",
      cc_elec.profile.key == "electrical"
      and "基尔霍夫电流定律" in cc_elec.prompt_vars()["glossary"]
      and "屈服强度" not in cc_elec.prompt_vars()["glossary"])

cc_ec = resolve_course_context(subject="电子商务基础")
check("仅凭课程名也能识别：电子商务基础 → 电商术语表",
      cc_ec.profile.key == "ecommerce"
      and "B2C" in cc_ec.prompt_vars()["glossary"]
      and "屈服强度" not in cc_ec.prompt_vars()["glossary"],
      f"profile={cc_ec.profile.key} name={cc_ec.course_name}")

cc_unknown = resolve_course_context(course_name="茶艺与茶营销基础")
uv = cc_unknown.prompt_vars()
check("未收录专业保留课程名与专业上下文、术语表用通用规范",
      cc_unknown.profile.key == "general"
      and uv["course_name"] == "茶艺与茶营销基础"
      and uv["glossary"] == GENERAL_GLOSSARY
      and "屈服强度" not in uv["glossary"], str(uv))

check("每个专业档案的术语表都非空且每条 >= 10 字",
      all(p.glossary and all(len(v) >= 10 for v in p.glossary.values())
          for p in PROFILES),
      str([p.key for p in PROFILES if not p.glossary]))

# ══════════════════════════════════════════════════════════
print("\n== 四、渲染：专业变量注入且不泄漏机械术语 ==")

all_major_replaced = True
leak: list[tuple[str, str]] = []
for item in B.BASELINES:
    # 用电商上下文渲染：所有 major_* 必须被替换、不能出现机械术语
    cc = resolve_course_context(major_name="电子商务")
    ctx = P.build_context(
        task=item["task"], payload_data={}, output_schema=item["output_schema"],
        glossary=cc.profile.glossary, course_context=cc,
    )
    sys_out, miss_s = P.render(item["system_prompt"], ctx)
    usr_out, miss_u = P.render(item["user_prompt"], ctx)
    if "{{major_" in sys_out or "{{major_" in usr_out or "{{glossary}}" in usr_out:
        all_major_replaced = False
    for word in ("屈服强度", "屈服极限", "三视图", "齿轮传动", "抗拉强度"):
        if word in sys_out or word in usr_out:
            leak.append((item["task"], word))
check("电商课程渲染全部场景：major_* 占位符全部替换", all_major_replaced)
check("电商课程渲染全部场景：不出现机械术语", not leak, str(leak[:5]))

mech_ctx = P.build_context(
    task="calibrate_difficulty", payload_data={},
    glossary=cc_mech.profile.glossary, course_context=cc_mech,
)
mech_out, _ = P.render(
    next(x["system_prompt"] for x in B.BASELINES if x["task"] == "calibrate_difficulty"),
    mech_ctx,
)
check("机械课程：难度校准提示词注入机械易混概念",
      "屈服强度 vs 屈服极限" in mech_out)

ec_ctx = P.build_context(
    task="calibrate_difficulty", payload_data={},
    glossary=cc_ec.profile.glossary, course_context=cc_ec,
)
ec_out, _ = P.render(
    next(x["system_prompt"] for x in B.BASELINES if x["task"] == "calibrate_difficulty"),
    ec_ctx,
)
check("电商课程：同一模板注入电商易混概念且不含机械句",
      "B2B vs B2C" in ec_out and "屈服强度" not in ec_out, ec_out[:120])

# 无课程上下文时：通用兜底，不落回机械
gen_ctx = P.build_context(task="calibrate_difficulty", payload_data={})
gen_out, gen_miss = P.render(
    next(x["system_prompt"] for x in B.BASELINES if x["task"] == "calibrate_difficulty"),
    gen_ctx,
)
check("无课程上下文：落到通用中职专业课表述、无机械术语、无缺变量",
      "屈服强度" not in gen_out and not gen_miss,
      f"miss={gen_miss} out={gen_out[:120]}")

# 旧模板（库里还是机械术语表）遇到电商课程也必须被覆盖
stale_template = SimpleNamespace(glossary=PROFILES[0].glossary)
resolved_glossary = P.resolve_render_glossary(stale_template, cc_ec)
check("旧模板自带机械术语表时，按课程专业覆盖为电商术语表",
      resolved_glossary.get("B2C") and "屈服强度" not in resolved_glossary)

# ══════════════════════════════════════════════════════════
print("\n== 五、显式 system_prompt 路径：占位符替换与教学对象抬头 ==")

class _FakePayload:
    def __init__(self, data, subject=None):
        self.data = data
        self.subject = subject
        self.images = []


class _FakeReq:
    def __init__(self, data, subject=None):
        self.task = "calibrate_difficulty"
        self.prompt_template_key = "jxzc.secondary_vocational.calibrate_difficulty"
        self.payload = _FakePayload(data, subject)
        self.output_schema = {"type": "object"}
        self.options = {}


from apps.ai.orchestrator import AIOrchestrator, CallContext  # noqa: E402

fake_req = _FakeReq({"course_code": "JXJC", "stem": "示例题"})
rendered_sys = P.render_system_prompt(
    "你是{{major_name}}教研员。例句：{{major_trap_examples}}", fake_req,
)
check("render_system_prompt 按课程编码 JXJC 注入机械专业变量",
      "机械制造类" in rendered_sys and "屈服强度" in rendered_sys
      and "{{" not in rendered_sys, rendered_sys)

fake_req_ec = _FakeReq({"course_name": "电子商务基础", "stem": "示例题"})
rendered_sys_ec = P.render_system_prompt(
    "你是{{major_name}}教研员。例句：{{major_trap_examples}}", fake_req_ec,
)
check("render_system_prompt 按课程名注入电商专业变量且无机械词",
      "电子商务类" in rendered_sys_ec and "B2B" in rendered_sys_ec
      and "屈服强度" not in rendered_sys_ec, rendered_sys_ec)

call_ctx = CallContext(org_id=1, system_prompt="专业：{{major_name}}｜课程：{{course_name}}")
built_sys, built_usr = AIOrchestrator._build_prompts(fake_req, call_ctx)
check("编排器显式 system_prompt 路径替换专业占位符",
      "专业：机械制造类" in built_sys and "{{" not in built_sys, built_sys)
check("编排器用户提示词带「教学对象（专业/课程）」抬头",
      "教学对象：中职专业课" in built_usr and "机械制造类" in built_usr
      and "JXJC" in built_usr, built_usr[:220])

# ══════════════════════════════════════════════════════════
print("\n" + "=" * 72)
print(f"中职专业课定位与提示词自适应：通过 {PASS} 项，失败 {FAIL} 项")
if FAILED:
    print("FAIL:")
    for name in FAILED:
        print("  -", name)
print("=" * 72)
sys.exit(1 if FAIL else 0)
