"""验收：框选切题 + 真题录入（P0-1~P0-4 后端主链）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_ENGINE=postgres ZF_DB_PORT=15433 ZF_DB_PASSWORD=zhifou ZF_CACHE=locmem \
    <py3.12> scripts/verify_exam_manual_segment.py

★★ 这个脚本要证明的是**一条动线能跑通**，而不是「每个函数单独对」：

    上传原卷 → 源文件留档 → 页表（行 + bbox）
      → 框一个矩形 → 识别成字段（题干/选项/分值/答案）
      → 框一块图 → 裁成 300dpi 配图
      → 用这些字段建一条**真题** → 确认它没进 question 表

  这条链上任何一环错位都**不会抛错**：
    · 坐标没换算 → 框吸附到别的行，识别出"隔壁那道题的题干"
    · 选项没走 `_resplit_options` → 4 个选项变 1 个，页面显示"选项齐全"
    · 裁图没换算 → 裁出一小块糊图，接口 200
    · 源文件没留档 → 框选页永远空白
  所以每一环都单独钉一条断言，且都带「错了会看到什么」的说明。

★ 全程 `transaction.atomic()` + `set_rollback(True)`：机构、用户、批次、
  页表、真题、配图 asset 一行都不落库，跑完零残留。
"""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()

from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.db import transaction  # noqa: E402
from rest_framework.test import APIClient  # noqa: E402

from apps.accounts.models import Role, User  # noqa: E402
from apps.exam.models import ExamItem, ExamPaper  # noqa: E402
from apps.ingest.models import IngestBatch, IngestItem, IngestPage  # noqa: E402
from apps.knowledge.models import Course, KnowledgeNode  # noqa: E402
from apps.media.models import Asset  # noqa: E402
from apps.media.storage import MemoryStorage, set_backend  # noqa: E402
from apps.org.models import Org, OrgType  # noqa: E402
from apps.questionbank.models import Question  # noqa: E402

PASS = 0
FAIL = 0
TAG = "mseg_"

BATCHES = "/api/v1/ingest/batches/"
PAPERS = "/api/v1/exams/papers/"


def check(label: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}")
    else:
        FAIL += 1
        print(f"  [FAIL] {label}   {extra}")


def data(resp):
    d = getattr(resp, "data", None)
    if isinstance(d, dict) and "data" in d:
        return d["data"]
    return d


# ══════════════════════════════════════════════════════════════
#  造一份「真题卷」（自建，不读任何存量文件）
# ══════════════════════════════════════════════════════════════
#
# ★ 用真 PDF（有文本层）而不是 mock：这条链上的坑全在**坐标**，
#   mock 掉渲染就等于把要验的东西验没了。


def build_paper_pdf() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    rows = [
        (72, "2020-2021 学年第一学期《机械基础》期末试卷", 15),
        (120, "1. 带传动的传动比 i = n1/n2 = d2/d1，若 d1=100mm，", 11),
        (140, "d2=200mm，则传动比为（  ）。", 11),
        (166, "A. 0.5  B. 1  C. 2  D. 4", 11),
        (192, "（4分）", 10),
        (232, "2. 渐开线齿轮的标准压力角为 20 度。", 11),
        (258, "A. 正确  B. 错误", 11),
        (284, "答案：1.C  2.A", 10),
    ]
    for y, text, size in rows:
        page.insert_text((72, y), text, fontsize=size, fontname="china-s")
    # 一块「图」：矩形 + 一对线（矢量，模拟机械图）
    page.draw_rect(pymupdf.Rect(72, 300, 272, 400), color=(0, 0, 0), width=1)
    page.draw_line(pymupdf.Point(72, 350), pymupdf.Point(272, 350),
                   color=(0, 0, 0), width=1)
    return doc.tobytes()


def main() -> int:
    print("=" * 74)
    print("框选切题 + 真题录入 · 后端主链验收（P0-1~P0-4）")
    print("=" * 74)

    set_backend(MemoryStorage())

    with transaction.atomic():
        org = Org.objects.create(name=f"{TAG}柳市职校", type=OrgType.SCHOOL)
        stranger_org = Org.objects.create(name=f"{TAG}别校", type=OrgType.SCHOOL)
        teacher = User.objects.create_user(
            username=f"{TAG}teacher", password="x", org=org,
            role=Role.TEACHER, real_name="框选老师",
        )
        stranger = User.objects.create_user(
            username=f"{TAG}stranger", password="x", org=stranger_org,
            role=Role.TEACHER, real_name="别校老师",
        )
        course = Course.objects.create(org=org, name="机械基础", code=f"{TAG}JXJC")
        node = KnowledgeNode.objects.create(
            org=org, course=course, name="带传动 · 传动比",
            subject="JXJC", code=f"{TAG}K01",
        )

        c = APIClient()
        c.force_authenticate(user=teacher)
        c2 = APIClient()
        c2.force_authenticate(user=stranger)

        q_before = Question.objects.count()

        # ══════════════════════════════════════════════════
        print("\n【A】上传原卷：源文件留档 + 页表落库（P0-1）")
        # ══════════════════════════════════════════════════
        pdf = build_paper_pdf()
        up = c.post(
            BATCHES,
            {"file": SimpleUploadedFile("2020真题.pdf", pdf,
                                        content_type="application/pdf"),
             # ★★ 框选录入走 MANUAL：不切题。若这里传 BANK，会凭空
             #   生成一批永远不用的 IngestItem，在「导入批次」列表里
             #   挂成「N 题待确认」——老师会以为有一批活没干。
             "purpose": "MANUAL"},
            format="multipart",
        )
        check("上传成功（框选录入模式）", up.status_code in (200, 201),
              str(up.content)[:300])
        batch_id = data(up)["batch_id"]
        batch = IngestBatch.objects.get(pk=batch_id)
        check("★★ 批次用途是 MANUAL（不是题库导入）",
              batch.purpose == "MANUAL", batch.purpose)
        check("★★ MANUAL 批次不建 IngestItem（切题确实跳过了）",
              IngestItem.objects.filter(batch=batch).count() == 0,
              str(IngestItem.objects.filter(batch=batch).count()))
        # ★★ 2026-11-04 判据改写：上传改成**异步**（`parse_job` 线程池）之后，
        #   响应里的 `pages/detected` 只能是「快照」——切题还没跑，必然是 0。
        #   原来那条「响应回显页数 ≥ 1」判的是同步时代的契约，现在必红，
        #   且红的原因与页表是否落库无关。这里改判**异步契约**：必须给出凭据。
        up_body = data(up) or {}
        check("★ 上传响应给出异步凭据（job_id / submitted）",
              bool(up_body.get("job_id")) and up_body.get("submitted") is True,
              str(up_body)[:300])

        # ★ 2026-11-09：`file_keys` 从「裸 id 数组」升级成「带角色的列表」
        #   （试卷 + 答案文件都要在里面）。读侧统一走 `filekeys`，
        #   这里**不许**再写 `int(batch.file_keys[0])` —— dict 会直接 TypeError。
        from apps.ingest import filekeys as _fk

        _paper_ids = _fk.paper_asset_ids(batch.file_keys)
        check("★★ 源文件已留档（`file_keys` 里有 PAPER）",
              bool(_paper_ids),
              "源文件没留档 → 框选无法 300dpi 重裁图，页图也渲染不出来")
        src = Asset.objects.filter(pk=_paper_ids[0]).first() if _paper_ids else None
        check("★ 源文件是 UPLOAD_SOURCE 且属于本校",
              src is not None and src.kind == "UPLOAD_SOURCE"
              and src.org_id == org.id,
              f"{getattr(src, 'kind', None)}")

        # ★★ 为什么在这里**同步**再跑一遍 `run_parse`：
        #   本脚本全程在一个未提交的 `transaction.atomic()` 里，而切题跑在
        #   `parse_job` 的线程池里 —— 线程用的是**另一条连接**，
        #   PostgreSQL READ COMMITTED 下看不到这个批次，会把它判成
        #   「批次 N 不存在」，页表于是永远是空的（脚本随即在页断言上崩）。
        #   `run_parse` 就是线程体里的那个纯函数，进程内调它 = 走同一条代码路径，
        #   只是不换线程。**不是**另写一份切题实现，断言才有意义。
        if not IngestPage.objects.filter(batch=batch).exists():
            from apps.ingest import parse_job as _pj

            _pj.run_parse(
                run_id=None, org_id=org.id, teacher_id=teacher.id,
                batch_id=batch_id, filename="2020真题.pdf", data=pdf,
                ai_scope=[], purpose="MANUAL",
                source_asset_id=(_paper_ids[0] if _paper_ids else None),
            )
            batch.refresh_from_db()

        pages = list(IngestPage.objects.filter(batch=batch).order_by("page_no"))
        check("★ 页表已落库（有行可吸附）", bool(pages), "没有页表 → 框选画布空白")
        rows = pages[0].lines if pages else []
        check("★ 行表带 bbox（4 个数）",
              bool(rows) and len(rows[0].get("bbox") or []) == 4,
              str(rows[:1]))
        # 72pt 处的字，200dpi 下 x ≈ 200px；若没换算会是 72
        check("★★ bbox 是图 px 而不是 PDF 点（72pt → ≈200px）",
              bool(rows) and abs(float(rows[0]["bbox"][0]) - 200) < 5,
              f"x0={rows[0]['bbox'][0] if rows else None}")
        check("★ 页表 DPI = 200", bool(pages) and pages[0].dpi == 200)

        # ══════════════════════════════════════════════════
        print("\n【B】页接口：清单 / 行表 / 页图（P0-2）")
        # ══════════════════════════════════════════════════
        r = c.get(f"{BATCHES}{batch_id}/pages/")
        body = data(r)
        check("页清单 1 页", r.status_code == 200 and len(body["pages"]) == 1,
              str(body)[:200])
        check("页清单标记可框选（rebuildable）", body.get("rebuildable") is True)

        r = c.get(f"{BATCHES}{batch_id}/pages/1/")
        # ★ 接口失败时 `data()` 可能返回 None —— 直接 `.get` 会把
        #   「接口 500」伪装成 AttributeError（上一轮就是这么崩的）。
        detail = data(r) or {}
        check("页详情返回行表",
              r.status_code == 200 and len(detail.get("lines") or []) >= 5,
              f"{r.status_code} {len(detail.get('lines') or [])} 行")

        r = c.get(f"{BATCHES}{batch_id}/pages/1/image/")
        check("页图字节流可下载（PNG）",
              r.status_code == 200 and r["Content-Type"] == "image/png"
              and len(r.content) > 5000,
              f"{r.status_code} {len(getattr(r, 'content', b''))}B")
        first_asset = IngestPage.objects.get(batch=batch, page_no=1).asset_id
        c.get(f"{BATCHES}{batch_id}/pages/1/image/")
        again = IngestPage.objects.get(batch=batch, page_no=1).asset_id
        check("★ 页图第二次访问复用同一张（不重复渲染）",
              first_asset == again,
              "每次打开都重渲染：20 页扫描件打开一次要两分钟")

        # ══════════════════════════════════════════════════
        print("\n【C】框选识别：整题 / 逐项（P0-3）")
        # ══════════════════════════════════════════════════

        def recognize(rect, field, page=1):
            return c.post(
                f"{BATCHES}{batch_id}/recognize/",
                {"page": page, "rect": rect, "field": field}, format="json",
            )

        # 第 1 题：题干两行（y≈320~400px 之间，200dpi 下 120pt≈333px）
        r = recognize([180, 300, 1900, 400], "STEM")
        stem = data(r)["value"]
        check("题干识别成功", r.status_code == 200 and "传动比" in stem, str(stem)[:80])
        check("★ 印刷题号剥下来单独存（printed_seq=1）",
              data(r).get("printed_seq") == 1, str(data(r).get("printed_seq")))
        check("★ 题干里不再带「1.」", not stem.startswith("1."), str(stem)[:20])

        r = recognize([180, 440, 1900, 480], "OPTIONS")
        opts = data(r).get("options") or []
        check("★★ 一行四个选项被拆开（4 项，不是 1 项）",
              len(opts) == 4, f"{len(opts)} 项：{[o.get('label') for o in opts]}")
        check("选项标签是卷面的 A/B/C/D",
              [o.get("label") for o in opts] == ["A", "B", "C", "D"],
              str([o.get("label") for o in opts]))
        check("选项内容对齐（A=0.5）",
              bool(opts) and opts[0].get("text") == "0.5",
              str(opts[:1]))

        r = recognize([180, 500, 400, 530], "SCORE")
        check("分值识别（4分 → 4）", data(r).get("value") == "4",
              str(data(r).get("value")))

        r = recognize([180, 300, 1900, 480], "ITEM")
        item_all = data(r)
        check("整题框选一次给全（题干+选项）",
              bool(item_all.get("value")) and len(item_all.get("options") or []) == 4,
              str(item_all)[:160])

        # 吸附：同一个框收紧/放松，结果必须一致（都贴回行 bbox）
        # ★ 不写死期望 y：PDF 的 insert_text 给的是**基线**，行 bbox 的 y0
        #   比基线高一个字高，写死数会随字号漂。吸附的性质是"稳定"。
        tight = data(recognize([200, 310, 1800, 340], "STEM"))["bbox"]
        loose = data(recognize([150, 300, 1900, 350], "STEM"))["bbox"]
        check("★★ 框微调不影响结果（吸附到行 bbox，不是按像素裁）",
              tight == loose, f"tight={tight} loose={loose}")

        # 越权
        r = c2.post(f"{BATCHES}{batch_id}/recognize/",
                    {"page": 1, "rect": [180, 300, 1900, 400], "field": "STEM"},
                    format="json")
        check("★ 别校老师认不到本校批次的框", r.status_code == 404, str(r.status_code))

        # ══════════════════════════════════════════════════
        print("\n【D】框选配图：300dpi 裁剪入库（P0-4）")
        # ══════════════════════════════════════════════════
        # 图区 y≈300~400pt → 200dpi 下 833~1111px
        r = c.post(f"{BATCHES}{batch_id}/figures/",
                   {"page": 1, "rect": [200, 840, 760, 1100]}, format="json")
        fig = data(r)
        check("配图裁剪成功", r.status_code == 200 and fig.get("asset_id"),
              str(fig)[:200])
        check("★ 配图是 QUESTION_FIGURE", (Asset.objects.filter(
            pk=fig.get("asset_id")).first() or Asset()).kind == "QUESTION_FIGURE")
        # 560px 的框（200dpi）→ 201.6pt → 300dpi 下 840px。若把 px 当点传，
        # 只会裁出 560/2.78 ≈ 202px 的一小块，而接口照样 200。
        check("★ 配图 300dpi（560px 框 → 约 840px）",
              fig.get("dpi") == 300 and 820 <= int(fig.get("width") or 0) <= 860,
              f"dpi={fig.get('dpi')} w={fig.get('width')}")

        # ══════════════════════════════════════════════════
        print("\n【E】框 → 出题：录一条真题（不改任何写入口）")
        # ══════════════════════════════════════════════════
        r = c.post(PAPERS, {
            "course_id": course.id, "title": "2020-2021 第一学期期末",
            "exam_type": "SCHOOL", "year": 2020, "item_count": 2,
            # ★ 批次锚点：录 25 题常常跨天，换台机器也要能接着录
            "source_batch_id": batch_id,
        }, format="json")
        check("建卷成功", r.status_code in (200, 201), str(r.content)[:200])
        paper_id = data(r)["id"]
        check("★★ 卷记住了录入批次（跨天续录靠它）",
              data(r).get("source_batch_id") == batch_id,
              str(data(r).get("source_batch_id")))

        r = c.post(f"{PAPERS}{paper_id}/items/", {
            "seq": 1, "question_type": "SINGLE_CHOICE",
            "stem_text": stem,
            # ★ 识别的选项已经是 `{label, text}`（真题口径），直接透传即可。
            #   这里若还做一次 `o["content_text"]` 的映射，会 KeyError ——
            #   而它同时说明"没人再检查键名了"。
            "options": opts,
            "answer_text": "C", "analysis_text": "",
            "cognitive_level": "APPLY", "score": "4",
            "node_ids": [node.id], "primary_node_id": node.id,
            "figure_asset_ids": [fig["asset_id"]],
            "source_ref": {"page": 1, "bbox": [180, 300, 1900, 350]},
        }, format="json")
        check("★ 用框选结果建题成功", r.status_code in (200, 201),
              str(r.content)[:300])
        item_id = data(r)["id"] if r.status_code in (200, 201) else None

        if item_id:
            it = ExamItem.objects.get(pk=item_id)
            check("题干与识别结果一致", it.stem_text == stem)
            check("★★ 选项 4 项且键名是 `text`（不是题库的 `content_text`）",
                  len(it.options) == 4 and "text" in it.options[0]
                  and "content_text" not in it.options[0],
                  str(it.options[:1]))
            check("分值落库（4）", float(it.score or 0) == 4.0, str(it.score))
            check("配图挂上了", it.figures.count() == 1, str(it.figures.count()))
            check("★★ 来源框落库（画布靠它把已录题画回去）",
                  (it.source_ref or {}).get("page") == 1
                  and len((it.source_ref or {}).get("bbox") or []) == 4,
                  str(it.source_ref))

        # ══════════════════════════════════════════════════
        print("\n【F】真题不进题库（结构性）")
        # ══════════════════════════════════════════════════
        check("★★ 全程录了真题，question 表一行没长",
              Question.objects.count() == q_before,
              f"{Question.objects.count()} vs {q_before}")
        check("★ 真题落在 exam_item", ExamItem.objects.filter(
            paper__course=course).count() == 1)

        # ══════════════════════════════════════════════════
        print("\n【G】框选批次不污染「导入批次」列表（P0-5）")
        # ══════════════════════════════════════════════════
        lst = c.get(BATCHES)
        ids = [b["id"] for b in data(lst)["items"]] if lst.status_code == 200 else []
        check("★★ 默认列表里看不到这个框选批次",
              batch_id not in ids, str(ids[:5]))
        lst2 = c.get(BATCHES, {"purpose": "MANUAL"})
        ids2 = ([b["id"] for b in data(lst2)["items"]]
                if lst2.status_code == 200 else [])
        check("★ 显式 ?purpose=MANUAL 能查到它", batch_id in ids2, str(ids2[:5]))

        print("\n" + "=" * 74)
        print(f"  通过 {PASS} / 失败 {FAIL}")
        print("=" * 74)
        transaction.set_rollback(True)

    set_backend(None)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
