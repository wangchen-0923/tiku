"""验收：第七轮 · 配图确认 / 图片预览 / 裁剪保留原图 / 一键分割 / 选项两列 / 自动匹配知识点难度。

    <py3.12> scripts/verify_ingest_round7.py

**这一轮改了什么**
  ① 核对界面给「待确认」的配图补了**确认入口**（原来全站一个都没有）。
  ② 图片预览显示不完全：选项图 38×26 的 `cover` 裁掉约 70%；配图主预览只有
     256px 宽也看不清。改成 `contain` + 撑满 + 点击看原图。
  ③ 裁剪后的勾选框从「另存为新素材（保留原图）」改成「保留原图」，默认不勾
     （= 默认替换，原图从本题移除）。
  ④ 选项图组「一键分割」：建议框 → 真裁 → 结果弹窗 → 确认后落 OPTION_A~D。
  ⑤ 选项区单列纵向 → 两列卡片。
  ⑥ 导入时默认跑「推荐知识点 + 推荐难度」，且候选知识点**按课程过滤**。

**判据**
  C01 路由已注册（`items/<id>/figures/<i>/confirm/`）
  C02 确认只改 `raw_segment.figures[i]`：清 `needs_review`、记 `confirmed_at`，
      **不新建/不改 `QuestionImage`**（业务口径：只标在核对阶段）
  C03 幂等：第二次 `already=True`，不报错
  C04 已入库的题**拒绝**确认（409），不是静默成功
  C05 机构隔离：别的机构拿这个 item 报 404
  S01 `suggest` 返回的 blocks 是**页图 px**，且落在传入的 rect 之内
  S02 `crop` 出来的 asset 是 `QUESTION_FIGURE`，尺寸与 block 相符
  S02b 页图 / 框内图 / 配图裁剪取**同一份** PDF（都经 `paper_pdf_bytes()`，
      渲染件优先）。V-162：裁剪曾取原件，页尺寸不同 → 右边缘被静默切掉
  S03 attach 4 张后 figures 里出现 OPTION_A~D，原 OPTIONS 那张还在
  S04 删掉原 OPTIONS 后：张数 = 原张数 - 1 + 4，且不再有 OPTIONS
  K01 知识点候选**按课程过滤**：给了 course_id，候选 node 全属该课程
  K02 不给科目时退回全校 —— 候选里同时含「这门课」与「临时课」的节点，
      这证明范围真的在起作用，而不是"恰好只有一门课"
      ★ 2026-11-15 起候选按科目均衡取样，所以「全校候选数」不再必然
        多于「单课候选数」（每门各取 ceil(200/科目数) 条）。
  K03 课程下没有绑任务的节点时，失败码是 `AI_NODE_NO_CANDIDATE` 且
      detail 里带 `course_id`（不然老师以为是模型不行）
  K04 难度判不出仍兜底 3 分并标 `DEFAULT`（业务口径：保留）
  U01 上传入参接受 `course_id`，跨机构课程被拒
  F01 前端：选项区是两列网格、选项图 `contain`、旧的 `imp__opt-thumb` 已删
  F02 前端：勾选框文案是「保留原图」，且默认不勾
  F03 前端：`aiScope` 默认含 node + difficulty，上传带科目范围（多选）

★ 所有写操作都在 `transaction.atomic()` + `set_rollback(True)` 里做：
  数据一定回滚。**唯一留下的痕迹是对象存储里几张裁出来的 PNG**
  （`crop` 先落文件再落行，行回滚了文件不会）。这是既有 `crop_figure`
  的行为，不是本轮引入的。
★ 不调真模型：`ai_assist._call` 全程被替换（`_CallSpy`）。
"""

from __future__ import annotations

import io
import os
import re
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

from django.db import transaction  # noqa: E402
from django.urls import resolve  # noqa: E402

from apps.ingest import ai_assist  # noqa: E402
from apps.ingest import pipeline  # noqa: E402
from apps.ingest.models import IngestBatch, IngestItem  # noqa: E402
from apps.knowledge.models import Course, KnowledgeNode  # noqa: E402
from apps.media.models import Asset, AssetKind  # noqa: E402
from apps.questionbank.models import QuestionImage  # noqa: E402

_results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    _results.append((name, bool(ok), detail))
    print(f"{'OK  ' if ok else 'FAIL'} {name}" + (f"  → {detail}" if detail else ""))


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ══════════════════════════════════════════════════════════════
#  C · 配图确认
# ══════════════════════════════════════════════════════════════

def part_confirm() -> None:
    # C01 路由
    m = resolve("/api/v1/ingest/items/1/figures/0/confirm/")
    check("C01 确认端点已注册",
          m.func.cls.__name__ == "IngestItemFigureConfirmView",
          getattr(m.func, "cls", type(m.func)).__name__)

    # 找一条**未入库**的、有图待确认的 item
    cand = None
    for it in (IngestItem.objects
               .filter(question__isnull=True)
               .select_related("batch").order_by("-id")[:400]):
        figs = (it.raw_segment or {}).get("figures") or []
        for i, f in enumerate(figs):
            if f.get("needs_review") and f.get("asset_id"):
                cand = (it, i)
                break
        if cand:
            break
    if cand is None:
        check("C02 确认只改 raw_segment（不改 QuestionImage）", False,
              "活库里找不到「未入库 + 有待确认配图」的校对项，无法验")
        check("C03 幂等", False, "无样本")
        check("C04 已入库拒绝", False, "无样本")
        check("C05 机构隔离", False, "无样本")
        return

    item, idx = cand
    before_qi = QuestionImage.objects.count()
    asset_id = (item.raw_segment or {})["figures"][idx].get("asset_id")

    with transaction.atomic():
        res = pipeline.confirm_figure(
            org_id=item.org_id, user=item.batch.created_by,
            item_id=item.id, index=idx,
        )
        after = IngestItem.objects.get(pk=item.id)
        fig = (after.raw_segment or {})["figures"][idx]
        check("C02 确认只改 raw_segment（不改 QuestionImage）",
              fig.get("needs_review") is None
              and bool(fig.get("confirmed_at"))
              and QuestionImage.objects.count() == before_qi,
              f"needs_review={fig.get('needs_review')} "
              f"confirmed_at={'有' if fig.get('confirmed_at') else '无'} "
              f"QuestionImage {before_qi}→{QuestionImage.objects.count()}")
        check("C02b 确认记了确认人与方式",
              fig.get("confirmed_by") and fig.get("confirm_method") == "MANUAL",
              f"by={fig.get('confirmed_by')} method={fig.get('confirm_method')}")
        check("C02c 确认没动 asset_id / attach_point",
              fig.get("asset_id") == asset_id
              and bool(fig.get("attach_point")),
              f"asset={fig.get('asset_id')} point={fig.get('attach_point')}")

        again = pipeline.confirm_figure(
            org_id=item.org_id, user=item.batch.created_by,
            item_id=item.id, index=idx,
        )
        check("C03 幂等（第二次 already=True，不报错）",
              again["confirmed"]["already"] is True,
              str(again["confirmed"]))

        # C04 已入库的题：**在事务里自己造一个**「已入库」状态再验。
        #   ★ 活库里 `IngestItem.question` 全为 NULL（这批还没入库），
        #     拿现成数据验 = 直接 skip；改成自建才验得动，而且会回滚。
        from apps.questionbank.models import Question

        some_q = Question.objects.values_list("id", flat=True).first()
        done = None
        if some_q:
            item.question_id = some_q
            item.save(update_fields=["question_id"])
            done = item
        if done is None:
            check("C04 已入库拒绝", False, "库里一道题都没有，造不出已入库状态")
        else:
            try:
                pipeline.confirm_figure(
                    org_id=done.org_id, user=done.batch.created_by,
                    item_id=done.id, index=0)
                check("C04 已入库拒绝", False, "没有报错（应当 409）")
            except Exception as e:  # noqa: BLE001
                msg = str(getattr(e, "detail", "") or e)
                check("C04 已入库拒绝", "已入库" in msg, msg[:80])

        # C05 机构隔离：库里只有一个机构，造不出第二家。
        #   ★ 用**不存在的机构 id** 验「过滤确实按 org 走」：
        #     若实现里漏了 org 条件，这里会成功而不是 404。
        #     这比 skip 弱，但能红 —— 写清楚它验的是什么。
        other = (IngestBatch.objects.exclude(org_id=item.org_id)
                 .values_list("org_id", flat=True).first())
        if other is None:
            other = (IngestBatch.objects.order_by("-org_id")
                     .values_list("org_id", flat=True).first()) + 1
        try:
            pipeline.confirm_figure(
                org_id=other, user=item.batch.created_by,
                item_id=item.id, index=idx)
            check("C05 机构隔离（用不存在的机构 id 验过滤存在）", False,
                  "别的机构也能确认（严重）")
        except Exception as e:  # noqa: BLE001
            msg = str(getattr(e, "detail", "") or e)
            check("C05 机构隔离（用不存在的机构 id 验过滤存在）",
                  "不存在" in msg, msg[:60])
        transaction.set_rollback(True)


# ══════════════════════════════════════════════════════════════
#  S · 一键分割
# ══════════════════════════════════════════════════════════════

def part_split() -> None:
    from apps.ingest import pages as PG

    # 找一条「OPTIONS 拼图 + 有 bbox_px」的样本
    cand = None
    for it in (IngestItem.objects.select_related("batch")
               .filter(question__isnull=True).order_by("-id")[:400]):
        for i, f in enumerate((it.raw_segment or {}).get("figures") or []):
            if (str(f.get("attach_point") or "") == "OPTIONS"
                    and f.get("bbox_px") and f.get("asset_id")):
                cand = (it, i)
                break
        if cand:
            break
    if cand is None:
        for k in ("S01", "S02", "S03", "S04"):
            check(f"{k} 一键分割", False, "活库里没有 OPTIONS 拼图样本")
        return

    item, idx = cand
    fig = (item.raw_segment or {})["figures"][idx]
    rect = [float(x) for x in fig["bbox_px"]]
    with transaction.atomic():
        sug = PG.suggest_montage(item.batch, fig.get("page") or 1, rect)
        blocks = sug.get("blocks") or []
        inside = all(
            b["rect"][0] >= rect[0] - 2 and b["rect"][1] >= rect[1] - 2
            and b["rect"][2] <= rect[2] + 2 and b["rect"][3] <= rect[3] + 2
            for b in blocks)
        check("S01 suggest 的块落在传入的框内（页图 px 口径一致）",
              bool(blocks) and inside,
              f"{len(blocks)} 块 · {'全部在内' if inside else '有块越界'}")

        cropped = []
        for b in blocks[:4]:
            asset, w, h = PG.crop_figure(
                item.batch, fig.get("page") or 1, b["rect"])
            bw = b["rect"][2] - b["rect"][0]
            bh = b["rect"][3] - b["rect"][1]
            cropped.append({"asset_id": asset.id, "width": w, "height": h,
                            "rect": b["rect"], "bw": bw, "bh": bh})
        kinds = set(Asset.objects.filter(
            pk__in=[c["asset_id"] for c in cropped]).values_list("kind", flat=True))
        # ★ 尺寸断言要**按 dpi 比例**，不能拿 px 直比：
        #   `suggest` 的块是 200dpi 页图 px，`crop` 是**从源文件按 300dpi**
        #   重裁（`FIGURE_CROP_DPI`），于是裁出来的图恒为 1.5 倍大。
        #   这是「更清晰」而不是「切歪了」—— 拿 1:1 比会把它判成 bug，
        #   而那正是本轮最容易写错的判据。
        k = PG.FIGURE_CROP_DPI / 200.0
        size_ok = all(abs(c["width"] - c["bw"] * k) <= 3
                      and abs(c["height"] - c["bh"] * k) <= 3 for c in cropped)
        check("S02 裁出来的是 QUESTION_FIGURE，且尺寸 = 块 × 300/200dpi",
              kinds == {AssetKind.QUESTION_FIGURE} and size_ok,
              f"{str(kinds)} · "
              + " / ".join(f'{c["width"]}x{c["height"]}（块 {int(c["bw"])}x'
                           f'{int(c["bh"])} × {k}）' for c in cropped[:2]))

        # ★★ S02b（2026-11-16 · V-162）：三处「按页取图」必须取**同一份**
        #   PDF。页图是按渲染件（`PAPER_PDF`）渲的，`bbox_px` 就只在那份上
        #   成立；而裁剪当初取 `paper_asset_ids()[0]`（原件）。两者页尺寸不同
        #   时 `render_clip_png` 的 `clip & page.rect` 会**静默求交**：
        #   同一块 322px 宽的框裁出 61px、20px 的两张窄条，界面照样显示"裁剪成功"。
        #   S02 只在"恰好抽到双源批次"时才抓得到，所以这里补一条源码口径守卫。
        psrc = read("server/apps/ingest/pages.py")
        # 先剥**注释与 docstring** 再扫：本项目的判据被自己写的反例字面量
        # 误伤过三次（PITFALLS「判据被自己写的反例注释判红」）。这一次是
        # `crop_figure` 的 docstring 里写着 `paper_asset_ids()[0]` 这个反例。
        code_only = re.sub(r'""".*?"""', "", psrc, flags=re.S)
        code_only = re.sub(r"'''.*?'''", "", code_only, flags=re.S)
        code_only = "\n".join(ln.split("#", 1)[0]
                              for ln in code_only.splitlines())

        def _body(fn: str) -> str:
            i = code_only.find(f"def {fn}(")
            if i < 0:
                return ""
            j = code_only.find("\ndef ", i + 1)
            return code_only[i:j if j > 0 else len(code_only)]

        users = ("ensure_page_asset", "clip_png_for_vision", "crop_figure")
        missing = [fn for fn in users if "paper_pdf_bytes(" not in _body(fn)]
        helper = _body("paper_pdf_bytes")
        order_ok = ("render_ids or filekeys.paper_asset_ids" in helper
                    and "ensure_pdf(" in helper)
        # 反向：三个调用方里**不许**再直取 `paper_asset_ids`（回退即 bug）
        direct = [fn for fn in users if "paper_asset_ids" in _body(fn)]
        check("S02b 页图 / 框内图 / 配图裁剪取同一份 PDF（都经 paper_pdf_bytes）",
              not missing and order_ok and not direct,
              f"未走该函数={missing or '无'} · 渲染件优先={order_ok} · "
              f"直取 PAPER={direct or '无'}")

        if len(cropped) < 4:
            check("S03 attach 4 张后出现 OPTION_A~D", False,
                  f"只切出 {len(cropped)} 块，样本不足 4")
            check("S04 删原拼图后张数正确", False, "上一步不成立")
            transaction.set_rollback(True)
            return

        before_n = len((IngestItem.objects.get(pk=item.id)
                        .raw_segment or {}).get("figures") or [])
        labels = [b.get("label") for b in blocks[:4]]
        points = [f"OPTION_{lb}" if lb else f"OPTION_{c}"
                  for lb, c in zip(labels, "ABCD")]
        r = pipeline.attach_figures(
            org_id=item.org_id, user=item.batch.created_by, item_id=item.id,
            figures=[{"asset_id": c["asset_id"], "attach_point": p}
                     for c, p in zip(cropped, points)],
            replace_index=None,
        )
        # ★ 返回的是 `serialize_item()` 的结果（dict），不是 model ——
        #   想拿 `raw_segment` 得再查一次库，`r["item"]` 里只有 figures。
        figs2 = r["item"].get("figures") or []
        got = {f.get("attach_point") for f in figs2}
        check("S03 attach 4 张后出现 OPTION_A~D",
              all(f"OPTION_{c}" in got for c in "ABCD")
              and "OPTIONS" in got,
              f"点位={sorted(x for x in got if x)}")

        pos = next(i for i, f in enumerate(figs2)
                   if str(f.get("attach_point") or "") == "OPTIONS")
        d = pipeline.remove_figure(
            org_id=item.org_id, user=item.batch.created_by,
            item_id=item.id, index=pos)
        figs3 = d["item"].get("figures") or []
        check("S04 删原拼图后：张数 = 原张数 - 1 + 4，且不再有 OPTIONS",
              len(figs3) == before_n - 1 + 4
              and not any(str(f.get("attach_point") or "") == "OPTIONS"
                          for f in figs3),
              f"{before_n} → {len(figs3)}")
        transaction.set_rollback(True)


# ══════════════════════════════════════════════════════════════
#  K · 知识点候选按课程过滤
# ══════════════════════════════════════════════════════════════

class _CallSpy:
    """替掉 `ai_assist._call`：只抓 payload，不调模型。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, **kwargs):  # noqa: ANN003
        self.calls.append(kwargs)
        return {"ok": False, "status": "STUB", "error": "spy",
                "prompt_source": "test", "prompt_version": None,
                "prompt_fallback": False, "call_log_id": None}


def part_knowledge() -> None:
    """K01–K04：候选知识点是否**真按课程过滤**。

    ★★ 为什么要在事务里**自建**一门课 + 一条节点，而不是拿活库数据比：
      这台库只有一门课有知识点，于是「全校 44 个」与「按课程 44 个」
      完全相等 —— 过滤没生效和过滤生效长得一模一样（本轮初版就是这样
      误判成 PASS 的）。自建一条别的课的节点，才能看出它有没有被排除。
    """
    from apps.knowledge.models import Chapter, Task

    org_id = (IngestBatch.objects.values_list("org_id", flat=True).first())
    if org_id is None:
        for k in ("K01", "K02", "K03", "K04"):
            check(k, False, "库里没有批次，取不到机构")
        return

    spy = _CallSpy()
    real = ai_assist._call
    ai_assist._call = spy  # type: ignore[assignment]
    try:
        with transaction.atomic():
            # ── 自建：一门临时课 + 章 + 任务 + 知识点（全部会回滚）──
            c2 = Course.objects.create(
                org_id=org_id, name="验收临时课R7", code="TMVR7")
            ch = Chapter.objects.create(
                org_id=org_id, course=c2, subject="验收", seq=1, name="临时章")
            tk = Task.objects.create(
                org_id=org_id, course=c2, chapter=ch, seq=1,
                name="临时任务", code="TMVR7-T1")
            n2 = KnowledgeNode.objects.create(
                org_id=org_id, course=c2, task=tk, subject="验收",
                name="临时知识点R7", code="TMVR7-K1")

            # 另一门「有节点」的课，用来做对照
            c1 = (Course.objects.filter(org_id=org_id, deleted_at__isnull=True)
                  .exclude(pk=c2.id).first())
            if c1 is None:
                for k in ("K01", "K02", "K03", "K04"):
                    check(k, False, "机构里没有别的课，无法做对照")
                transaction.set_rollback(True)
                return

            def nodes_of(course_id):
                spy.calls.clear()
                ai_assist._suggest_node(
                    org_id=org_id, teacher_id=None,
                    item={"stem_text": "测试", "qtype": "SINGLE_CHOICE"},
                    course_id=course_id)
                return [n["node_id"] for n in
                        (spy.calls[-1]["payload"].get("nodes") or [])] \
                    if spy.calls else []

            ids_c1 = nodes_of(c1.id)
            ids_c2 = nodes_of(c2.id)
            ids_all = nodes_of(None)

            check("K01 按课程过滤：别的课的节点不进候选",
                  ids_c1 and n2.id not in ids_c1,
                  f"课{c1.id} 候选 {len(ids_c1)} 个，临时课节点缺席="
                  f"{n2.id not in ids_c1}")
            check("K02 对照：这门课的节点能进候选（证明不是「全空」）",
                  ids_c2 == [n2.id],
                  f"课{c2.id} 候选 {ids_c2} · 期望 [{n2.id}]")
            # ★ 2026-11-15 改判据：原来是「全校候选数 > 单课候选数」。
            #   多科目均衡取样之后这个不等式**不再成立** —— 每门课各取
            #   ceil(200/科目数) 条，科目越多每门越少，总数可以少于单课的 200。
            #   而这条判据真正要证明的是「退回全校时别的课也在候选里」，
            #   所以改成直接看「临时课节点在」且「原课的节点也在」。
            check("K02b 不给科目时候选覆盖全部科目（不再按单课截断）",
                  n2.id in ids_all and any(i in ids_all for i in ids_c1),
                  f"全校 {len(ids_all)} 个 vs 单课 {len(ids_c1)} 个")

            # K03：一门完全没有节点的课
            c3 = Course.objects.create(
                org_id=org_id, name="验收空课R7", code="TMVR7E")
            spy.calls.clear()
            ok, code, detail = ai_assist._suggest_node(
                org_id=org_id, teacher_id=None,
                item={"stem_text": "测试", "qtype": "SINGLE_CHOICE"},
                course_id=c3.id)
            check("K03 空课程报 NO_CANDIDATE 且 detail 带 course_id",
                  (not ok) and code == "AI_NODE_NO_CANDIDATE"
                  and f"course_id={c3.id}" in detail,
                  f"{code} · {detail[:70]}")
            transaction.set_rollback(True)
    finally:
        ai_assist._call = real  # type: ignore[assignment]

    # K04 难度兜底
    src = read("server/apps/ingest/ai_assist.py")
    has_default = re.search(
        r'DEFAULT_DIFFICULTY|difficulty_source"\]\s*=\s*"DEFAULT"', src)
    check("K04 难度判不出仍兜底 3 分并标 DEFAULT（业务口径：保留）",
          bool(has_default), "找到兜底写入点" if has_default else "没找到兜底写入点")


# ══════════════════════════════════════════════════════════════
#  U · 上传入参
# ══════════════════════════════════════════════════════════════

def part_upload() -> None:
    from apps.ingest.serializers import IngestUploadSerializer

    org_id = IngestBatch.objects.values_list("org_id", flat=True).first()
    course = Course.objects.filter(org_id=org_id, deleted_at__isnull=True).first()
    if course is None:
        check("U01 上传接受 course_id", False, "库里没有课程")
        return

    s = IngestUploadSerializer(
        data={"file": io.BytesIO(b"x"), "course_id": course.id},
        context={"org_id": org_id})
    # FileField 需要真实 name，用 SimpleUploadedFile 更稳
    from django.core.files.uploadedfile import SimpleUploadedFile

    s = IngestUploadSerializer(
        data={"file": SimpleUploadedFile("t.docx", b"x"),
              "course_id": course.id},
        context={"org_id": org_id})
    ok = s.is_valid()
    check("U01 上传接受 course_id", ok and s.validated_data.get("course_id") == course.id,
          f"valid={ok} errors={s.errors}")

    # ★ 库里只有一个机构 → 在事务里**自建第二个**（会回滚）。
    #   拿"不存在的 org_id" 也能过这一关，但那验的是"没这个机构"，
    #   不是"课程属于别的机构"—— 后者才是真正要拦的情况。
    from apps.org.models import Org

    with transaction.atomic():
        other = Org.objects.create(name="验收临时机构R7")
        s2 = IngestUploadSerializer(
            data={"file": SimpleUploadedFile("t.docx", b"x"),
                  "course_id": course.id},
            context={"org_id": other.id})
        ok2 = s2.is_valid()
        check("U02 跨机构课程被拒", (not ok2)
              and "不属于当前机构" in str(s2.errors),
              str(s2.errors)[:90])
        # ★ 反向：同一机构要放行，否则上面那条可能只是"一律拒"
        s3 = IngestUploadSerializer(
            data={"file": SimpleUploadedFile("t.docx", b"x"),
                  "course_id": course.id},
            context={"org_id": org_id})
        check("U03 同机构课程放行（反向断言）", s3.is_valid(), str(s3.errors)[:60])
        transaction.set_rollback(True)


# ══════════════════════════════════════════════════════════════
#  F · 前端静态判据
# ══════════════════════════════════════════════════════════════

def part_frontend() -> None:
    imp = read("web/src/views/ImportView.vue")
    crop = read("web/src/components/ingest/FigureCropDialog.vue")
    api = read("web/src/api/ingest.ts")

    check("F01a 选项区是两列网格",
          re.search(r"\.imp__opts\s*\{[^}]*grid-template-columns:\s*"
                    r"repeat\(2", imp) is not None,
          "找到 repeat(2, minmax(0, 1fr))")
    check("F01b 选项图用 contain（不再 cover 裁切）",
          re.search(r'fit="contain" class="imp__opt-fig"', imp) is not None,
          "找到 imp__opt-fig + contain")
    check("F01c 旧的 40×28 缩略图样式已删",
          ".imp__opt-thumb" not in imp, "无 imp__opt-thumb")
    check("F01d 配图主预览可点击看原图",
          "preview-src-list" in imp, "有 preview-src-list")

    check("F02a 勾选框文案是「保留原图」",
          "保留原图</el-checkbox>" in crop, "找到文案")
    check("F02b 默认不保留（keepOriginal 初值 false）",
          re.search(r"const keepOriginal = ref\(false\)", crop) is not None,
          "初值 false")
    check("F02c 旧文案「另存为新素材」已删",
          "另存为新素材" not in crop, "无残留")

    check("F03a aiScope 默认含 node + difficulty",
          re.search(r"aiScope = ref<I\.AiScope\[\]>\(\s*\[[^\]]*'node'",
                    imp) is not None
          and re.search(r"aiScope = ref<I\.AiScope\[\]>\(\s*\[[^\]]*'difficulty'",
                        imp) is not None,
          "两项都在默认值里")
    check("F03b 上传带科目范围（2026-11-15 起为多选；空 = 全部科目）",
          "course_ids" in api and "uploadCourseIds" in imp,
          "api 有 course_ids · 页面上传框有 uploadCourseIds")

    # 一键分割弹窗：三条不变量
    dlg = read("web/src/components/ingest/OptionSplitDialog.vue")
    check("F04a 分割前不写库（确认按钮才写）",
          "async function commit" in dlg and "replace_index: null" in dlg,
          "commit 里 attach（追加）")
    check("F04b 先挂新的、再删原拼图（顺序不能反）",
          dlg.index("attachItemFigures") < dlg.index("deleteFigure"),
          "attach 在 delete 之前")
    check("F04c 没有页内坐标时不猜（明确说不能自动分割）",
          "没有页内坐标" in dlg, "有降级说明")


def main() -> int:
    print("=" * 64)
    print("第七轮验收 · 配图/预览/裁剪/分割/选项布局/知识点难度")
    print("=" * 64)
    part_confirm()
    print("-" * 64)
    part_split()
    print("-" * 64)
    part_knowledge()
    print("-" * 64)
    part_upload()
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
