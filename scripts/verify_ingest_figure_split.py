"""验收：四选项图的批量裁剪、挂载与「存进图库」（V-100）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_DB_PASSWORD=zhifou ZF_DB_ENGINE=pg ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_figure_split.py

★★ 修的是什么：
   一张图里并排四个小图（四选项题），切题时被识别成**一张**。后端当时
   只有「按一个框裁一张」和「搬已有的图」两个能力 —— 后者要求 `index`
   必填，所以**刚裁出来的图根本进不了它**。于是这道四选一只能挂一张图，
   剩下三个选项没有图，而界面不报错。

★★ 本脚本不真裁图：裁图要先有带页表的 PDF 批次，跑一次要几秒、还会在
   媒体库里留下图片。这里用**既有的配图资源**代替「刚裁出来的图」，
   检验后半段（挂载 + 建族 + 约束）。前半段（裁）用参数校验覆盖：
   「框数超限」「框非法」这两类错误必须在进几何运算之前就被拦住。

判据：
  F01 批量裁图：空 rects / 坏 rect / 超 8 个 → 都在校验层被拒
  F02 四个 asset 分别挂到 A~D，raw.figures 多出四条
  F03 同一张图重复提交 → 改挂载点，不新增（一图不许挂两处）
  F04 建族后是 1 正 3 干扰，且 `is_complete()`
  F05 只有 3 张选项图还建族 → 400，并说清「先挂满四张」
  F06 正解字母不在 A~D 里 → 400，不许瞎猜
  F07 没选知识点（算不出课程）→ 400，不许用默认课程兜底
  F08 选项图只落 `QuestionImage.attach_point`，`QuestionOption` 不写第二份
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.common.constants import AssetKind  # noqa: E402
from apps.figure.models import FamilyRole, FigureAsset, FigureFamily  # noqa: E402
from apps.ingest.models import IngestBatch, IngestItem  # noqa: E402
from apps.media.models import Asset  # noqa: E402

PASSED = 0
FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def code_of(resp) -> str:  # noqa: ANN001
    try:
        return str((resp.data or {}).get("code") or "")
    except Exception:  # noqa: BLE001
        return ""


def msg_of(resp) -> str:  # noqa: ANN001
    try:
        d = resp.data or {}
        return str(d.get("message") or d.get("detail") or d)
    except Exception:  # noqa: BLE001
        return str(getattr(resp, "data", ""))


def main() -> int:  # noqa: C901
    admin = (User.objects.filter(username="admin").first()
             or User.objects.filter(is_active=True).first())
    org_id = getattr(admin, "org_id", None) or 1
    client = APIClient()
    client.force_authenticate(user=admin)

    assets = list(Asset.objects.filter(
        org_id=org_id, kind=AssetKind.QUESTION_FIGURE,
    ).values_list("pk", flat=True)[:4])
    if len(assets) < 4:
        check("本机构至少有 4 张配图资源（验收前置）", False,
              f"只有 {len(assets)} 张，无法验证四选项")
        print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
        return 1

    try:
        with transaction.atomic():
            batch = IngestBatch.objects.create(
                org_id=org_id, created_by=admin, source_type="PDF")

            print("\n【F01 · 批量裁图的参数校验】")
            r = client.post(
                f"/api/v1/ingest/batches/{batch.id}/figures/batch/",
                {"page": 1, "rects": []}, format="json")
            check("空 rects → 400", r.status_code == 400, f"{r.status_code} {msg_of(r)}")

            r = client.post(
                f"/api/v1/ingest/batches/{batch.id}/figures/batch/",
                {"page": 1, "rects": [[10, 10, 5, 5]]}, format="json")
            check("右下角小于左上角 → 400", r.status_code == 400,
                  f"{r.status_code} {msg_of(r)}")

            r = client.post(
                f"/api/v1/ingest/batches/{batch.id}/figures/batch/",
                {"page": 1, "rects": [[0, 0, 10, 10]] * 9}, format="json")
            check("超过 8 个框 → 400", r.status_code == 400,
                  f"{r.status_code} {msg_of(r)}")

            # 页表不存在时也不能直接裁 —— 否则 crop_figure 会抛 500
            r = client.post(
                f"/api/v1/ingest/batches/{batch.id}/figures/batch/",
                {"page": 1, "rects": [[0, 0, 100, 100]]}, format="json")
            check("没有页表 → 404（不是 500）", r.status_code == 404,
                  f"{r.status_code} {msg_of(r)}")

            # ── 造一条有知识点的校对项 ──
            from apps.knowledge.models import KnowledgeNode

            node = (KnowledgeNode.objects.for_org(org_id)
                    .filter(task__isnull=False).first())
            if node is None:
                check("有可用的知识点（验收前置）", False, "库里没有挂任务的知识点")
                transaction.set_rollback(True)
                print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
                return 1

            item = IngestItem.objects.create(
                org_id=org_id, batch=batch, seq=9101,
                raw_segment={
                    "kind": "single", "qtype": "SINGLE_CHOICE",
                    "stem_text": "下列三视图中画法正确的是（  ）",
                    "options": [{"label": c, "content_text": f"选项{c}"}
                                for c in "ABCD"],
                    "answer": {"labels": ["A"]}, "answer_raw": "A",
                    "node_id": node.id, "difficulty": 3,
                },
            )

            print("\n【F02 · 四个 asset 分别挂到 A~D】")
            body = {"figures": [
                {"asset_id": assets[i], "attach_point": f"OPTION_{c}"}
                for i, c in enumerate("ABCD")
            ]}
            r = client.post(
                f"/api/v1/ingest/items/{item.id}/figures/attach/",
                body, format="json")
            check("挂载 200", r.status_code == 200, f"{r.status_code} {msg_of(r)}")
            item.refresh_from_db()
            figs = (item.raw_segment or {}).get("figures") or []
            check("raw.figures 有 4 条", len(figs) == 4, str(len(figs)))
            points = sorted(str(f.get("attach_point")) for f in figs)
            check("挂载点正好是 OPTION_A~D",
                  points == [f"OPTION_{c}" for c in "ABCD"], str(points))
            check("全部标成人工调整（binding_method=MANUAL）",
                  all(f.get("binding_method") == "MANUAL" and f.get("manual")
                      for f in figs),
                  str([(f.get("binding_method"), f.get("manual")) for f in figs]))

            print("\n【F03 · 同一张图不许挂两处】")
            r = client.post(
                f"/api/v1/ingest/items/{item.id}/figures/attach/",
                {"figures": [{"asset_id": assets[0], "attach_point": "STEM"}]},
                format="json")
            item.refresh_from_db()
            figs2 = (item.raw_segment or {}).get("figures") or []
            check("重复提交不新增条目", len(figs2) == 4, str(len(figs2)))
            moved = next((f for f in figs2 if f.get("asset_id") == assets[0]), {})
            check("那张图的挂载点被改成 STEM",
                  moved.get("attach_point") == "STEM", str(moved.get("attach_point")))

            # 改回 OPTION_A，后面的建族要用
            client.post(
                f"/api/v1/ingest/items/{item.id}/figures/attach/",
                {"figures": [{"asset_id": assets[0], "attach_point": "OPTION_A"}]},
                format="json")
            item.refresh_from_db()

            print("\n【F04 · 存进图库：1 正 3 干扰】")
            fam_body = {
                "figures": [
                    {"asset_id": assets[i], "attach_point": f"OPTION_{c}"}
                    for i, c in enumerate("ABCD")
                ],
                "family": {
                    "view_kind": "FRONT", "figure_type": "THREE_VIEW",
                    "subject_shape": "验收临时支架", "correct_label": "A",
                },
            }
            r = client.post(
                f"/api/v1/ingest/items/{item.id}/figures/attach/",
                fam_body, format="json")
            check("建族 200", r.status_code == 200, f"{r.status_code} {msg_of(r)}")
            fam_info = (r.data or {}).get("data", {}).get("family") or {}
            fam_id = fam_info.get("id")
            check("返回了族的完整性判定", "is_complete" in fam_info, str(fam_info))
            if fam_id:
                fam = FigureFamily.objects.filter(pk=fam_id).first()
                rows = list(FigureAsset.objects.filter(family=fam)
                            .values_list("family_role", flat=True))
                check("族内正好 1 张正确画法",
                      rows.count(FamilyRole.CORRECT) == 1, str(rows))
                check("族内正好 3 张干扰画法",
                      rows.count(FamilyRole.DISTRACTOR) == 3, str(rows))
                check("族被判定为够出题（is_complete）",
                      fam.is_complete(), str(rows))
                check("族记了共同形体与视图种类",
                      fam.subject_shape == "验收临时支架" and fam.view_kind == "FRONT",
                      f"{fam.subject_shape}/{fam.view_kind}")

            print("\n【F05 · 只有 3 张选项图还建族 → 拒绝】")
            item3 = IngestItem.objects.create(
                org_id=org_id, batch=batch, seq=9102,
                raw_segment={
                    "kind": "single", "qtype": "SINGLE_CHOICE",
                    "stem_text": "验收临时题：只有三张图", "options": [],
                    "node_id": node.id, "difficulty": 3,
                },
            )
            r = client.post(
                f"/api/v1/ingest/items/{item3.id}/figures/attach/",
                {"figures": [
                    {"asset_id": assets[0], "attach_point": "OPTION_A"},
                    {"asset_id": assets[1], "attach_point": "OPTION_B"},
                    {"asset_id": assets[2], "attach_point": "OPTION_C"},
                ], "family": {
                    "view_kind": "FRONT", "figure_type": "THREE_VIEW",
                    "subject_shape": "验收临时支架", "correct_label": "A",
                }}, format="json")
            check("3 张建族 → 400", r.status_code == 400,
                  f"{r.status_code} {msg_of(r)}")
            check("提示说的是「先把四张都挂上」",
                  "四张" in msg_of(r) or "OPTION_A~D" in msg_of(r), msg_of(r))

            print("\n【F06 · 正解字母对不上 → 拒绝】")
            r = client.post(
                f"/api/v1/ingest/items/{item.id}/figures/attach/",
                {"figures": [
                    {"asset_id": assets[i], "attach_point": f"OPTION_{c}"}
                    for i, c in enumerate("ABCD")
                ], "family": {
                    "view_kind": "FRONT", "figure_type": "THREE_VIEW",
                    "subject_shape": "验收临时支架",
                    # ★ 这四张挂在 A~D 上，正解写 E —— 说明填的人没看这四张图
                    "correct_label": "E",
                }}, format="json")
            check("正解写成 A~D 之外 → 400", r.status_code == 400,
                  f"{r.status_code} {msg_of(r)}")
            check("提示指出正解必须是这道题的正确答案",
                  "正解" in msg_of(r) or "A/B/C/D" in msg_of(r), msg_of(r))

            print("\n【F07 · 没选知识点 → 不许用默认课程兜底】")
            item7 = IngestItem.objects.create(
                org_id=org_id, batch=batch, seq=9103,
                raw_segment={
                    "kind": "single", "qtype": "SINGLE_CHOICE",
                    "stem_text": "验收临时题：没选知识点", "options": [],
                    "difficulty": 3,   # ★ 故意不给 node_id
                },
            )
            r = client.post(
                f"/api/v1/ingest/items/{item7.id}/figures/attach/",
                {"figures": [
                    {"asset_id": assets[i], "attach_point": f"OPTION_{c}"}
                    for i, c in enumerate("ABCD")
                ], "family": {
                    "view_kind": "FRONT", "figure_type": "THREE_VIEW",
                    "subject_shape": "验收临时支架", "correct_label": "A",
                }}, format="json")
            check("没选知识点建族 → 400", r.status_code == 400,
                  f"{r.status_code} {msg_of(r)}")
            check("提示让老师先选知识点", "知识点" in msg_of(r), msg_of(r))

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        check("接口用例未抛异常", False, f"{type(exc).__name__}: {exc}")

    print("\n【F08 · 选项图只落 QuestionImage.attach_point】")
    svc = (ROOT / "server/apps/questionbank/services.py").read_text(encoding="utf-8")
    # ★ 必须剥注释：那段代码上面正好有一句「**不写** `QuestionOption.image_asset`」
    #   的说明，不剥就会把**解释规则的那句话**当成违规。
    svc_code = "\n".join(
        re.sub(r"#.*$", "", line) for line in svc.splitlines())
    check("services 里没有把图写到 QuestionOption 上",
          not re.search(r"QuestionOption[^\n]{0,80}image_asset", svc_code),
          "出现了 QuestionOption.image_asset，等于绕过逐图确认")
    check("选项图走 attach_point",
          "attach_point" in svc_code)

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：" + "；".join(FAILS))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
