# -*- coding: utf-8 -*-
"""P0.5 方框专项演示造数：从模板226复制一份，第一个填空 item 打开 box。

★ 幂等：按固定名称 + org 定位，重复跑只更新这一份，不碰原模板。
"""
from __future__ import annotations

import copy
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ.pop("ZF_DB_ENGINE", None)
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1", "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou", "ZF_DB_USER": "zhifou", "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ[k] = v

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

_db = settings.DATABASES["default"]
print(f"连库自检 {_db['HOST']}:{_db['PORT']}/{_db['NAME']}")
assert str(_db["PORT"]) == "15433", "端口不是 15433，拒绝继续"

from apps.sheet.layout import build_layout  # noqa: E402
from apps.sheet.models import SheetTemplate  # noqa: E402

SRC_ID = 226
NAME = "P0.5 封闭小方框验收副本"

src = SheetTemplate.objects.get(pk=SRC_ID)
sections = copy.deepcopy(src.sections or [])
touched = 0
for sec in sections:
    if sec.get("type") != "FILL_BLANK":
        continue
    for i, it in enumerate(sec.get("items") or []):
        if i == 0 and "box" not in it:
            it["box"] = {"h_mm": 8}
            touched += 1
assert touched == 1, f"预期只开 1 道小题的 box，实际 {touched}"

style_dict = (src.style.as_engine_dict()
              if hasattr(src.style, "as_engine_dict") else dict(src.style or {}))
built = build_layout(
    style=style_dict, sections=sections,
    template_name=NAME, version=1,
)

tpl = SheetTemplate.objects.filter(org_id=src.org_id, name=NAME).first()
if tpl is None:
    tpl = SheetTemplate(org_id=src.org_id, name=NAME)
    print("新建演示模板")
else:
    print("复用演示模板")

tpl.style = copy.deepcopy(src.style or {})
tpl.sections = sections
tpl.question_types = copy.deepcopy(src.question_types or {})
tpl.layout_json = built.layout
tpl.page_count = built.page_count
tpl.question_count = src.question_count
tpl.total_score = src.total_score
tpl.threshold_config = copy.deepcopy(src.threshold_config or {})
tpl.status = "DRAFT"
tpl.version = 1
tpl.created_by_id = src.created_by_id
tpl.save()

blanks = built.layout["pages"][0]["fill_blanks"][0]["lines"][0]["blanks"]
print(f"演示模板 id={tpl.id} name={tpl.name} status={tpl.status}")
print("首个填空 blank keys =", sorted(blanks[0].keys()))
print("box =", blanks[0].get("box"))
print("完成：/sheets/%s/edit 右侧预览应显示封闭虚线框" % tpl.id)
