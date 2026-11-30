"""验收：导入试卷的「手动切题」入口（V-101）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_DB_PASSWORD=zhifou ZF_DB_ENGINE=pg ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_manual_crop.py

★★ 修的是什么：
   自动切题漏掉的题（`分析题` 这种没有 ABCD 选项、标题写法又花的大题），
   老师在画布上框得出来、也看得见识别结果，**却没有按钮把它变成一条题**。
   原因是 `manual.recognize()` 是只读的（它自己写着「识别即写库会让框错一次
   变成库里错一条」），而 `IngestItem` 全程只在 `start_batch()` 里批量创建。
   于是「框→看→存」这条链断在第三步。

★★ 落点必须仍是题库那条线：手切出来的题进 `IngestItem`，走正常校对→入库
   （`apply_batch`→`question`）。真题批次（`purpose=MANUAL`）一律拒绝 ——
   两条线一但串了，真题会进组卷池（`usable_for_paper()` 按状态筛，不看来源），
   而 `ExamItem → Question` 的桥接是明令不做的事。

★★ 本脚本用**合成行表**（自己写 `IngestPage.lines`），不跑 OCR：
   要验的是「框里的行 → 一条 IngestItem」的转换，不是 OCR 准不准。

判据：
  M01 BANK 批次手动切 3 道题 → 3 条 PENDING，seq 各不相同且接在已有题后面
  M02 选项非空且键名是 `content_text`（`text` 一个都不许留 —— V-78 反方向）
  M03 题干**不含**选项行 / 答案行（脏题干在界面上看不出来）
  M04 每题都写 `source_ref{page, bbox}`（画布要靠它把已录题画回去）
  M05 分析题：老师指定题型就按指定的来，答案走 `{text:...}`；不指定时
      推断结果必须带 `TYPE_INFERRED` 告警（不许静默按单选）；乱填题型 400
  M06 真题批次（purpose=MANUAL）→ 400，且提示指明去「真题 → 框选录入」
  M07 空框 / 太小的框 → 400，不许落一条空题
  M08 批次状态从 UPLOADED 推到 REVIEWING
  M09 `exam_item` 行数**不变**（手切不许往真题表里写）
  M10 前端已登记 `MANUAL_CROP` 的人话（否则告警又变成裸代码）
  M11 前端入口真的挂上了：工具栏有按钮、对话框先识别再落库、画回已录题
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

from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import User  # noqa: E402
from apps.exam.models import ExamItem  # noqa: E402
from apps.ingest.models import (  # noqa: E402
    IngestBatch,
    IngestBatchStatus,
    IngestItem,
    IngestItemStatus,
    IngestPage,
)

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


def msg_of(resp) -> str:  # noqa: ANN001
    try:
        d = resp.data or {}
        return str(d.get("message") or d.get("detail") or d)
    except Exception:  # noqa: BLE001
        return str(getattr(resp, "data", ""))


#: 合成行表：一页 1000×1600 px，三道题竖着排。
#: ★ 行 bbox 用图 px（与 `IngestPage.lines` 的 help_text 一致），
#:   `manual.lines_in()` 是按横向重叠率判选中的，y 重叠不看。
def _lines() -> list[dict]:
    rows: list[tuple[str, float, float]] = [
        # 第 1 题：单选 + 四个选项 + 答案
        ("1. 下列三视图中画法正确的是（  ）", 10, 100),
        ("A. 图甲", 10, 130),
        ("B. 图乙", 200, 130),
        ("C. 图丙", 390, 130),
        ("D. 图丁", 580, 130),
        ("答案：A", 10, 165),
        # 第 2 题：分析题（没有选项）
        ("2. 分析题", 10, 300),
        ("请说明该机构中曲柄存在的条件，并写出判断步骤。", 10, 330),
        ("答案：最短杆与最长杆长度之和小于等于其余两杆长度之和。", 10, 380),
        # 第 3 题：判断题
        ("3. 曲柄摇杆机构中一定存在急回特性。（  ）", 10, 560),
        ("答案：错", 10, 600),
    ]
    out: list[dict] = []
    for text, x, y in rows:
        h = 22
        w = min(900, max(60, len(text) * 13))
        out.append({
            "text": text,
            "bbox": [float(x), float(y), float(x + w), float(y + h)],
            "y": float(y),
        })
    return out


def main() -> int:  # noqa: C901
    admin = (User.objects.filter(username="admin").first()
             or User.objects.filter(is_active=True).first())
    org_id = getattr(admin, "org_id", None) or 1
    client = APIClient()
    client.force_authenticate(user=admin)

    exam_before = ExamItem.objects.count()

    try:
        with transaction.atomic():
            bank = IngestBatch.objects.create(
                org_id=org_id, created_by=admin, source_type="PDF",
                purpose="BANK", status=IngestBatchStatus.UPLOADED)
            IngestPage.objects.create(
                batch=bank, page_no=1, width=1000, height=1600, dpi=200,
                lines=_lines())

            # ★ 先放一条「自动切题切出来的题」，验证手动补的 seq 接在后面
            IngestItem.objects.create(
                org_id=org_id, batch=bank, seq=1,
                raw_segment={"kind": "single", "qtype": "SINGLE_CHOICE",
                             "stem_text": "自动切出来的第 1 题",
                             "options": [], "answer": None},
                status=IngestItemStatus.PENDING)

            url = f"/api/v1/ingest/batches/{bank.id}/items/"

            print("\n【M01 · 手动切三个框 → 三条 PENDING】")
            rects = [
                [0, 90, 1000, 200],     # 第 1 题（含选项与答案行）
                [0, 290, 1000, 420],    # 第 2 题（分析题）
                [0, 550, 1000, 640],    # 第 3 题（判断题）
            ]
            codes: list[int] = []
            for i, rect in enumerate(rects, 1):
                r = client.post(url, {"page": 1, "rect": rect}, format="json")
                check(f"第 {i} 个框切题 → 201",
                      r.status_code == 201,
                      f"{r.status_code} {msg_of(r)}")
                data = (r.data or {}).get("data") or {}
                item = data.get("item") or {}
                codes.append(int(item.get("id") or 0))

            items = list(IngestItem.objects.filter(batch=bank)
                         .order_by("seq"))
            check("批次里现在有 4 条题（1 自动 + 3 手动）",
                  len(items) == 4, f"{len(items)} 条")
            manual_items = [it for it in items if it.id in codes]
            check("三条手动题都是 PENDING",
                  all(it.status == IngestItemStatus.PENDING
                      for it in manual_items),
                  str([it.status for it in manual_items]))
            seqs = [it.seq for it in items]
            check("seq 各不相同且接在已有题后面",
                  len(set(seqs)) == 4 and min(seqs) == 1
                  and sorted(seqs) == list(range(1, 5)), str(seqs))

            print("\n【M02 · 选项键名必须是题库口径 content_text】")
            q1 = next(it for it in manual_items if it.seq == 2)
            raw1 = q1.raw_segment or {}
            opts = raw1.get("options") or []
            check("第 1 题切出 4 个选项", len(opts) == 4, str(opts))
            check("选项内容非空",
                  all(str(o.get("content_text") or "").strip() for o in opts),
                  str(opts))
            check("键名是 content_text（不是 text）",
                  all("content_text" in o and "text" not in o for o in opts),
                  str([sorted(o) for o in opts]))
            check("选项字母是 A~D",
                  [o.get("label") for o in opts] == list("ABCD"),
                  str([o.get("label") for o in opts]))

            print("\n【M03 · 题干必须扣掉选项行与答案行】")
            stem = str(raw1.get("stem_text") or "")
            check("题干有内容", bool(stem.strip()), repr(stem))
            check("题干里没有 `A. 图甲` 这类选项行",
                  "A. 图甲" not in stem and "B. 图乙" not in stem, repr(stem))
            check("题干里没有 `答案：` 行",
                  "答案" not in stem, repr(stem))
            check("题干保留了题号前的正文",
                  "三视图" in stem, repr(stem))

            print("\n【M04 · 每题都写 source_ref{page, bbox}】")
            for it in manual_items:
                ref = it.source_ref or {}
                check(f"seq={it.seq} 的 source_ref 有 page 与 bbox",
                      ref.get("page") == 1 and len(ref.get("bbox") or []) == 4,
                      str(ref))

            print("\n【M05 · 分析题：老师选了题型就按题型走】")
            r = client.post(
                url, {"page": 1, "rect": rects[1], "qtype": "ANALYSIS"},
                format="json")
            check("带 qtype=ANALYSIS 切题 → 201", r.status_code == 201,
                  f"{r.status_code} {msg_of(r)}")
            data = (r.data or {}).get("data") or {}
            # ★ 走接口返回的扁平结构（`serialize_item` 是扁平的，
            #   不是原样吐 `raw_segment`）
            raw2 = (data.get("item") or {})
            # ★ 自动判型对「只有一段答案文字、没有选项也没有 ____」的分析题
            #   只能给出「无法判断 → 仍然按单选」，然后入库时才炸。所以
            #   手动切题必须允许老师直接指定题型，且指定了就不再猜。
            check("题型就是老师选的 ANALYSIS",
                  raw2.get("qtype") == "ANALYSIS", str(raw2.get("qtype")))
            ans2 = raw2.get("answer") or {}
            check("答案存成 {text: ...} 而不是解析成字母",
                  "text" in ans2 and ans2.get("text"), str(ans2))
            check("没有 ABCD 选项", not (raw2.get("options") or []),
                  str(raw2.get("options")))
            check("选了题型就不再记 TYPE_INFERRED",
                  not any(str(w).startswith("TYPE_INFERRED")
                          for w in (raw2.get("warnings") or [])),
                  str(raw2.get("warnings")))

            print("\n【M05b · 不选题型时不静默：推断结果带告警】")
            r = client.post(url, {"page": 1, "rect": rects[1]}, format="json")
            check("不传 qtype 也能切 → 201", r.status_code == 201,
                  f"{r.status_code} {msg_of(r)}")
            data = (r.data or {}).get("data") or {}
            raw3 = (data.get("item") or {})
            warns3 = [str(w) for w in (raw3.get("warnings") or [])]
            # ★ 2026-11-02（G1）：判据意图不变 —— **不许静默**，
            #   必须有一条老师看得见的告警。变的是兜底口径：
            #   原「猜单选 + TYPE_INFERRED」→ 现「按分析题 + TYPE_UNKNOWN_AS_ANALYSIS」
            #   （猜单选会让入库报 ANSWER_UNPARSED，猜分析题至少能入库）。
            check("推断不出题型时带告警让老师核对"
                  "（TYPE_INFERRED / TYPE_UNKNOWN_AS_ANALYSIS）",
                  any(w.startswith("TYPE_INFERRED")
                      or w.startswith("TYPE_UNKNOWN_AS_ANALYSIS")
                      for w in warns3),
                  str(warns3))
            check("手切一律带 MANUAL_CROP 提示",
                  any(w.startswith("MANUAL_CROP") for w in warns3), str(warns3))

            print("\n【M05c · 题型不在枚举里 → 400】")
            r = client.post(
                url, {"page": 1, "rect": rects[1], "qtype": "随便写的"},
                format="json")
            check("非法题型 → 400", r.status_code == 400,
                  f"{r.status_code} {msg_of(r)}")

            print("\n【M06 · 真题批次不许往里塞题库题】")
            manual_batch = IngestBatch.objects.create(
                org_id=org_id, created_by=admin, source_type="PDF",
                purpose="MANUAL", status=IngestBatchStatus.REVIEWING)
            IngestPage.objects.create(
                batch=manual_batch, page_no=1, width=1000, height=1600,
                lines=_lines())
            r = client.post(
                f"/api/v1/ingest/batches/{manual_batch.id}/items/",
                {"page": 1, "rect": [0, 90, 1000, 200]}, format="json")
            check("MANUAL 批次 → 400", r.status_code == 400,
                  f"{r.status_code} {msg_of(r)}")
            check("提示指向「真题 → 框选录入」",
                  "真题" in msg_of(r), msg_of(r))
            check("没有偷偷落库",
                  IngestItem.objects.filter(batch=manual_batch).count() == 0)

            print("\n【M07 · 空框 / 太小的框不许落空题】")
            # ★ 判据用「前后条数不变」而不是写死的 4：前面 M05/M05b 又切了两条，
            #   写死数字会让这条断言在别处改动后变成「看起来坏了其实没坏」。
            before_n = IngestItem.objects.filter(batch=bank).count()
            r = client.post(url, {"page": 1, "rect": [0, 1200, 1000, 1400]},
                            format="json")
            check("框到空白处 → 400", r.status_code == 400,
                  f"{r.status_code} {msg_of(r)}")
            r = client.post(url, {"page": 1, "rect": [10, 100, 14, 106]},
                            format="json")
            check("框太小 → 400", r.status_code == 400,
                  f"{r.status_code} {msg_of(r)}")
            r = client.post(url, {"page": 1, "rect": [500, 100, 100, 200]},
                            format="json")
            check("右下角小于左上角 → 400", r.status_code == 400,
                  f"{r.status_code} {msg_of(r)}")
            r = client.post(url, {"page": 9, "rect": [0, 90, 1000, 200]},
                            format="json")
            check("页码不存在 → 404（不是 500）", r.status_code == 404,
                  f"{r.status_code} {msg_of(r)}")
            check("四次失败都没有落库",
                  IngestItem.objects.filter(batch=bank).count() == before_n,
                  f"{before_n} → {IngestItem.objects.filter(batch=bank).count()}")

            print("\n【M08 · 批次状态推进到 REVIEWING】")
            bank.refresh_from_db()
            check("状态从 UPLOADED 变成 REVIEWING",
                  bank.status == IngestBatchStatus.REVIEWING, bank.status)

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        check("接口用例未抛异常", False, f"{type(exc).__name__}: {exc}")

    print("\n【M09 · 手切不往真题表里写】")
    check("exam_item 行数不变", ExamItem.objects.count() == exam_before,
          f"修前 {exam_before}，现在 {ExamItem.objects.count()}")

    print("\n【M10 · 前端登记了 MANUAL_CROP 的人话】")
    ts = (ROOT / "web/src/constants/ingestWarnings.ts").read_text(
        encoding="utf-8")
    check("MANUAL_CROP 在 INGEST_WARNINGS 里", "MANUAL_CROP" in ts)
    check("后端产的码与前端登记的一致",
          "MANUAL_CROP" in (ROOT / "server/apps/ingest/pipeline.py").read_text(
              encoding="utf-8"))
    # 手动题的告警必须落进 raw_segment.warnings，否则校对页看不到
    src = (ROOT / "server/apps/ingest/pipeline.py").read_text(encoding="utf-8")
    check("手切时写进 raw_segment.warnings",
          "MANUAL_CROP" in src and "warnings" in src)

    print("\n【M11 · 前端入口真的挂上了】")
    view = (ROOT / "web/src/views/ImportView.vue").read_text(encoding="utf-8")
    dlg_path = ROOT / "web/src/components/ingest/ManualCropDialog.vue"
    check("存在手动切题对话框组件", dlg_path.exists())
    dlg = dlg_path.read_text(encoding="utf-8") if dlg_path.exists() else ""

    check("题目页引用了手动切题对话框", "ManualCropDialog" in view)
    check("工具条有「手动切题」按钮", "手动切题" in view)
    check("真题录入批次不显示这个入口（purpose !== 'MANUAL'）",
          "purpose !== 'MANUAL'" in view,
          "没判 purpose，真题批次会点进来再吃 400")
    check("切完重新拉整批（不是只 push 一条）",
          "onManualCreated" in view and "openBatch(id)" in view)

    # ★ 分两步：先 recognize 看一眼，再 createManualItem 落库。
    #   合成一步就回到「框歪一次 = 库里错一条」的坑里。
    i_rec = dlg.find("I.recognize(")
    i_new = dlg.find("I.createManualItem(")
    check("对话框先「看一眼」再「存下来」", 0 <= i_rec < i_new,
          f"recognize 位置 {i_rec}，createManualItem 位置 {i_new}")
    check("落库只走手动切题接口，没拿 patchItem 兜底",
          "patchItem" not in dlg)
    check("画布把已录的题画回去（防止重复录）", "existing" in dlg)

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：" + "；".join(FAILS))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
