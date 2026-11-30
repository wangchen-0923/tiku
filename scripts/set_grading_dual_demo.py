# -*- coding: utf-8 -*-
"""一次性：给机构 1 配双评模型（P1 演示/验收用）。

只写 `org.ai_config["grading_dual"]`，不碰其他配置。
双评默认关闭（请求参数 `dual=false`），所以这项配置不会改变任何
现有调用的行为——只有显式要求双评时才生效。
"""
import json
import os
import sys

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")
os.environ["DJANGO_SETTINGS_MODULE"] = "zhifou.settings.local"
os.environ["ZF_CACHE"] = "locmem"
os.environ["ZF_DB_PORT"] = "15433"

import django  # noqa: E402

django.setup()

from apps.org.models import Org  # noqa: E402

org = Org.objects.get(pk=1)
cfg = dict(org.ai_config or {})
cfg["grading_dual"] = {
    "models": ["deepseek-flash", "deepseek-v4-pro"],
    "threshold_ratio": 0.2,
    "merge": "lower",
    "third_arbitration": True,
}
org.ai_config = cfg
org.save(update_fields=["ai_config", "updated_at"])
print(json.dumps(org.ai_config, ensure_ascii=False, indent=2))
