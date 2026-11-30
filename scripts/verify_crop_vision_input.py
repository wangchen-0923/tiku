# -*- coding: utf-8 -*-
"""P0.5：精确题块图 → AI 视觉输入的专项验证。

★ 覆盖「接通」而不是只查函数存在：
  · 任务注册为视觉（队列/限流/路由都只走 vision，不许静默降级成文本）
  · prompt 模板落表、场景清单齐全
  · 大题框 = 模板框 ∪ 切图墨迹；上下文图按 mm 正确裁出 base64
  · 真实调用：切图 asset_id → MediaService → image_url part → 转录结果
  · 转录只读：分数/状态/方法一字未改
"""
from __future__ import annotations

import base64
import io
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ["ZF_CACHE"] = "locmem"
for k, v in {
    "ZF_DB_HOST": "127.0.0.1", "ZF_DB_PORT": "15433",
    "ZF_DB_NAME": "zhifou", "ZF_DB_USER": "zhifou", "ZF_DB_PASSWORD": "zhifou",
}.items():
    os.environ[k] = v

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:      # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from apps.ai.limits import bucket_of  # noqa: E402
from apps.ai.models import AIPromptTemplate, AITask  # noqa: E402
from apps.ai.prompt_baseline import GRADING_CROP_TRANSCRIBE  # noqa: E402
from apps.ai.prompts import PROMPT_SCENES, scene_key  # noqa: E402
from apps.ai.routing import DEFAULT_ROUTES, VISION_TASKS  # noqa: E402
from apps.grading.crop_vision import (  # noqa: E402
    CropVisionService, _crop_section_b64, _section_box_with_ink,
)
from apps.grading.models import ScoreResult  # noqa: E402

TASK = AITask.GRADING_CROP_TRANSCRIBE.value
PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  {'[OK]  ' if ok else '[FAIL]'} {name}"
          + (f"  —— {detail}" if detail else ""))


def test_registration() -> None:
    print("\n【V1】视觉任务登记")
    check("AITask 有新任务", TASK == "grading_crop_transcribe", TASK)
    check("进入 VISION_TASKS", TASK in VISION_TASKS)
    check("限流桶 = vision", bucket_of(TASK) == "vision", bucket_of(TASK))
    check("提示词场景清单包含它", TASK in PROMPT_SCENES)
    routes = DEFAULT_ROUTES.get(TASK) or []
    check("默认路由有候选", bool(routes), str(routes))
    check("★ 候选只含 vision 档（不许降到文本）",
          all("vision" in r.model for r in routes),
          str([r.model for r in routes]))
    check("基线 key 与 scene_key 一致",
          GRADING_CROP_TRANSCRIBE["key"] == scene_key(TASK),
          GRADING_CROP_TRANSCRIBE["key"])
    tpl = AIPromptTemplate.objects.filter(
        key=scene_key(TASK), status="ACTIVE").first()
    check("★ 模板表已有生效模板", tpl is not None,
          f"version={getattr(tpl, 'version', None)}")


def test_geometry() -> None:
    print("\n【V2】大题框与上下文图")
    tpl_box = {"x_mm": 22.0, "y_mm": 206.79, "w_mm": 166.0, "h_mm": 30.9}
    crop = SimpleNamespace(
        page_no=1, sheet_seq=31,
        scan_card=SimpleNamespace(sheet_template=SimpleNamespace(
            layout_json={
                "questions": [{"seq": 31, "section_order": 3}],
                "pages": [{"section_boxes": [
                    {"section_order": 3, **tpl_box}]}],
            })),
        rect_json={"x_mm": 30.76, "y_mm": 204.8,
                   "w_mm": 25.17, "h_mm": 8.0},
    )
    box = _section_box_with_ink([crop])
    check("★ 模板框与越界墨迹取并集",
          box is not None and abs(box["y_mm"] - 204.8) < 0.02
          and abs((box["x_mm"] + box["w_mm"])
                  - (22.0 + 166.0)) < 0.02,
          str(box))

    from PIL import Image

    img = Image.new("RGB", (800, 1131), "white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw = _crop_section_b64(
        buf.getvalue(),
        {"x_mm": 22.0, "y_mm": 206.79, "w_mm": 166.0, "h_mm": 30.9},
        page_w_mm=210.0, page_h_mm=297.0,
    )
    check("上下文图产出 base64", bool(raw), f"长度={len(raw or '')}")
    if raw:
        patch = Image.open(io.BytesIO(base64.b64decode(raw)))
        scale = 800 / 210.0
        check("★ 裁图尺寸按 mm→px 换算",
              abs(patch.width - 166 * scale) <= 2
              and abs(patch.height - 30.9 * scale) <= 2,
              f"{patch.size} vs {(round(166*scale), round(30.9*scale))}")


def test_real_call() -> None:
    print("\n【V3】真实调用（演示记录：作业3277 / 学生608 / 填空题）")
    # ★★ 不写死 `score_result` 主键：`prepare_fill_equiv_demo.py` 每次都
    #   清理并重建这条演示记录，主键**每次都不一样**。写死 id 的判据
    #   会在重跑一次准备脚本后永久变红，而红的原因是「id 变了」，
    #   不是「功能坏了」——那种红会训练人忽略红灯。
    #   这里按「作业 + 学生 + 填空题」定位，并把实际命中的 id 打出来。
    sr = (
        ScoreResult.objects.filter(
            assignment_id=3277, student_id=608,
            paper_item__question__type="FILL_BLANK",
        ).order_by("-id").first()
    )
    if sr is None:
        check("演示记录存在", False,
              "作业3277 / 学生608 下没有填空题评分记录，"
              "请先跑 prepare_fill_equiv_demo.py")
        return
    print(f"  命中演示记录 score_result={sr.id} item={sr.paper_item_id}")
    before = (sr.score, sr.is_correct, sr.method, sr.state)
    res = CropVisionService.transcribe_score(
        org_id=1, score_result_id=sr.id, operator_id=1)
    check("转录成功", res["status"] == "OK",
          f'status={res["status"]} error={res["error"]}')
    kinds = [i.get("kind") for i in (res.get("images") or [])]
    check("★ 输入含精确题块图", "题块" in kinds, str(kinds))
    check("转录拿到文本", bool(res.get("transcription")),
          str(res.get("transcription")))
    check("模型是真实视觉模型", "deepseek" in (res.get("model") or "").lower(),
          str(res.get("model")))
    check("调用日志有 id", bool(res.get("call_log_id")),
          str(res.get("call_log_id")))

    from apps.ai.models import AICallLog

    log = AICallLog.objects.filter(pk=res.get("call_log_id")).first()
    check("★ 调用日志记录了图像", bool(log and log.request_images),
          f"images={len(log.request_images) if log else 0}")
    check("调用日志模板为本场景",
          bool(log and log.prompt_template_key == scene_key(TASK)),
          str(getattr(log, "prompt_template_key", "")))

    sr.refresh_from_db()
    after = (sr.score, sr.is_correct, sr.method, sr.state)
    check("★★ 转录只读：分数/状态/方法没变", before == after,
          f"{before} → {after}")


def main() -> int:
    test_registration()
    test_geometry()
    test_real_call()
    print("\n" + "=" * 70)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    print("=" * 70)
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        return 1
    print("  ✓ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
