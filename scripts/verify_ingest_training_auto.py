"""验收：G 组 · 切题训练自动化（配图归因 + 方案 A 入口 + 不可变快照）。

    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" \
    ZF_DB_PORT=15433 ZF_CACHE=locmem \
    <py3.12> scripts/verify_ingest_training_auto.py

★★ 修的是什么（用户原话）：

    「切题训练不是不要了，而是要重做。能否在确认题目的过程中，
     系统记录教师对切题图片的改动，自动完训练？」

    原训练页要求老师**专门**去一个页面逐条判定 —— 那件事老师不会做，
    于是训练页常年样本不足（`MIN_FIXES_FOR_DRAFT=5` 永远凑不齐）。
    老师真正在做的动作是「在校对页改配图归属」，而这个动作本身就是
    一份 ground truth：系统给了 `attach_point=STEM`，老师改成 `OPTION_B`
    = 标了一条「挂载点判错」。本组把它自动记下来，训练页变成复核器。

★★ 顺手修掉的一个真缺陷（不是本组需求，但挡着本组）：

    `pipeline.move_figure()` 里 `if target.id == src.id: raise "目标题目与当前题目相同"`
    —— 而素材管理抽屉改挂载点时传的就是 `target_seq = 自己的 seq`，
    于是 **B1 的「归属」动作点了就 400**，界面只说「改归属失败」。
    G03/G04 卡住它。

判据：
  G01 第八类原因 `FIGURE_ATTACH`（枚举 / REASON_GUIDE / 下发 9 类）
  G02 改配图归属 → 自动记一条 AUTO + FIGURE_ATTACH + 待复核
  G03 同题改挂载点可用（不再 400）
  G04 挂载点已占用时拒绝，不许静默覆盖
  G05 撤销自动拆分也记（自动拆分被否 = 更强的证据）
  G06 待复核计数只数 AUTO 且未复核（MANUAL / 已复核不算）
  G07 复核：CONFIRMED 进画像、REJECTED 不进，且都不再待复核
  G08 `seg_snapshot` 不可变：改了题干，`before` 仍是切题原文（不被污染）
  G09 few_shot：FIGURE_ATTACH 的 ground truth 是挂载点；无快照不出示例
  G10 前端：首页「N 条待复核」+ 训练页复核区 + API 接线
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

from apps.accounts.models import User  # noqa: E402
from apps.ai.models import (  # noqa: E402
    AIFeedback,
    AIFeedbackAction,
    AIFeedbackSource,
    FeedbackReason,
)
from apps.ingest import pipeline, training  # noqa: E402
from apps.ingest.models import (  # noqa: E402
    IngestBatch,
    IngestBatchStatus,
    IngestItem,
    IngestItemStatus,
)

PASSED = 0
FAILS: list[str] = []

VIEW_VUE = ROOT / "web" / "src" / "views" / "ImportView.vue"
TRAIN_VUE = ROOT / "web" / "src" / "views" / "IngestTrainingView.vue"
API_TS = ROOT / "web" / "src" / "api" / "ingest.ts"
PIPELINE_PY = ROOT / "server" / "apps" / "ingest" / "pipeline.py"
TRAINING_PY = ROOT / "server" / "apps" / "ingest" / "training.py"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  OK    {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}" + (f"\n        {detail}" if detail else ""))


def _mk_item(batch, *, seq: int, stem: str, figs: list[dict]) -> IngestItem:
    raw = {"kind": "single", "qtype": "SINGLE_CHOICE", "stem_text": stem,
           "options": [{"label": "A", "content_text": "甲"},
                       {"label": "B", "content_text": "乙"}],
           "figures": figs}
    return IngestItem.objects.create(
        org_id=batch.org_id, batch=batch, seq=seq, raw_segment=raw,
        status=IngestItemStatus.PENDING,
        source_ref={"page": 1, "seg_snapshot": pipeline._seg_snapshot(raw)})


def main() -> int:  # noqa: C901
    admin = User.objects.filter(username="admin").first()
    org_id = getattr(admin, "org_id", None) or 1

    print("\n【G01 · 第八类原因 FIGURE_ATTACH】")
    check("枚举里有 FIGURE_ATTACH",
          FeedbackReason.FIGURE_ATTACH in FeedbackReason.values,
          str(FeedbackReason.values))
    check("REASON_GUIDE 有对应处置要求（不许只有枚举没文案）",
          FeedbackReason.FIGURE_ATTACH in training.REASON_GUIDE)
    vals = [r["value"] for r in training.reasons()]
    check("下发接口给出 9 类（前端不许自己写一份）",
          len(vals) == 9 and FeedbackReason.FIGURE_ATTACH in vals, str(vals))
    # ★ 与 CAPTION 的区别必须说得清：否则会被合成一类
    guide = training.REASON_GUIDE.get(FeedbackReason.FIGURE_ATTACH) or ""
    check("处置要求讲的是挂载点（不是剥图注）",
          "挂载点" in guide and "选项" in guide, guide[:60])

    try:
        with transaction.atomic():
            b = IngestBatch.objects.create(
                org_id=org_id, created_by=admin, source_type="PDF",
                purpose="BANK", status=IngestBatchStatus.REVIEWING,
                detected_count=2, parse_log={"filename": "g-verify.pdf"})

            print("\n【G02 · 改配图归属 → 自动记一条待复核】")
            it = _mk_item(b, seq=1, stem="题干原文",
                          figs=[{"asset_id": 9101, "attach_point": "STEM",
                                 "binding_method": "SEQUENCE"}])
            base_before = AIFeedback.objects.for_org(org_id).filter(
                business_type=training.TRAIN_BUSINESS_TYPE,
                source=AIFeedbackSource.AUTO).count()
            res = pipeline.move_figure(
                org_id=org_id, user=admin, item_id=it.id, index=0,
                target_seq=1, attach_point="OPTION_B")
            check("改归属成功（这动作本身可用）",
                  res["moved"]["attach_point"] == "OPTION_B", str(res["moved"]))
            fb = (AIFeedback.objects.for_org(org_id)
                  .filter(business_type=training.TRAIN_BUSINESS_TYPE,
                          business_id=it.id, source=AIFeedbackSource.AUTO)
                  .order_by("-id").first())
            check("自动记了一条反馈（不额外占老师一秒钟）",
                  fb is not None
                  and AIFeedback.objects.for_org(org_id).filter(
                      business_type=training.TRAIN_BUSINESS_TYPE,
                      source=AIFeedbackSource.AUTO).count() == base_before + 1)
            check("来源是 AUTO（不是老师手动判的）",
                  fb is not None and fb.source == AIFeedbackSource.AUTO,
                  str(fb and fb.source))
            check("原因是 FIGURE_ATTACH",
                  fb is not None and fb.reason == FeedbackReason.FIGURE_ATTACH,
                  str(fb and fb.reason))
            check("初始为待复核（不直接进画像）",
                  fb is not None and fb.review_state == "",
                  str(fb and fb.review_state))
            check("diff 记的是挂载点 from → to",
                  fb is not None
                  and any(d.get("from") == "STEM" and d.get("to") == "OPTION_B"
                          for d in (fb.diff or [])),
                  str(fb and fb.diff))
            check("记的是 MODIFIED（改了才算证据）",
                  fb is not None and fb.action == AIFeedbackAction.MODIFIED)

            print("\n【G03 · 同题改挂载点可用（原来 400）】")
            # ★ 修前：`target.id == src.id` 直接 raise，
            #   而素材管理抽屉改挂载点传的就是自己的 seq → B1 的归属动作点了就 400。
            it2 = _mk_item(b, seq=2, stem="第二题",
                           figs=[{"asset_id": 9102, "attach_point": "STEM",
                                  "binding_method": "SEQUENCE"}])
            r2 = pipeline.move_figure(
                org_id=org_id, user=admin, item_id=it2.id, index=0,
                target_seq=2, attach_point="OPTION_A")
            check("同题改挂载点不再被拦",
                  r2["moved"]["attach_point"] == "OPTION_A", str(r2["moved"]))
            it2.refresh_from_db()
            figs2 = it2.raw_segment["figures"]
            check("图没有被挪走（index 位置不变）",
                  len(figs2) == 1 and figs2[0]["asset_id"] == 9102, str(figs2))
            # ★ 同题改点却不给 attach_point = 什么都没改还回 200，那是静默失败
            try:
                pipeline.move_figure(org_id=org_id, user=admin, item_id=it2.id,
                                     index=0, target_seq=2, attach_point="")
                check("同题改点不给 attach_point → 拒绝（不许静默无变化）",
                      False, "返回了 200 但什么都没改")
            except Exception as exc:  # noqa: BLE001
                check("同题改点不给 attach_point → 拒绝（不许静默无变化）",
                      "attach_point" in str(exc), str(exc))

            print("\n【G03b · 跨题移动撞上占用点：不拒绝、也不覆盖】")
            # ★ 这两条都不能走：
            #   · 拒绝 → 「把图挪过去」整个失败，老师得先改那张再挪一次；
            #   · 覆盖 → 「刚才那张图不见了」，既不报错也没记录。
            #   规范口径是 AMBIGUOUS + 待确认：两张都在，新图待老师处理。
            dst = _mk_item(b, seq=5, stem="第五题",
                           figs=[{"asset_id": 9131, "attach_point": "STEM"}])
            src5 = _mk_item(b, seq=6, stem="第六题",
                            figs=[{"asset_id": 9132, "attach_point": "STEM"}])
            r5 = pipeline.move_figure(org_id=org_id, user=admin,
                                      item_id=src5.id, index=0,
                                      target_item_id=dst.id, attach_point="STEM")
            dst.refresh_from_db()
            figs5 = dst.raw_segment["figures"]
            check("跨题移动撞占用点 → 不拒绝（动作本身完成）",
                  r5["moved"]["attach_point"] == "STEM")
            check("两张图都还在（没有静默覆盖）",
                  len(figs5) == 2
                  and {f["asset_id"] for f in figs5} == {9131, 9132},
                  str([f["asset_id"] for f in figs5]))
            moved5 = next(f for f in figs5 if f["asset_id"] == 9132)
            check("新图标 needs_review（AMBIGUOUS + 待确认）",
                  moved5.get("needs_review") is True, str(moved5))
            check("attach_debug 写明「未覆盖」",
                  "未覆盖" in str(moved5.get("attach_debug") or {}),
                  str(moved5.get("attach_debug")))

            print("\n【G04 · 挂载点已占用 → 不许静默覆盖】")
            it3 = _mk_item(b, seq=3, stem="第三题",
                           figs=[{"asset_id": 9111, "attach_point": "STEM"},
                                 {"asset_id": 9112, "attach_point": "OPTION_C"}])
            try:
                pipeline.move_figure(org_id=org_id, user=admin, item_id=it3.id,
                                     index=0, target_seq=3,
                                     attach_point="OPTION_C")
                check("挂到已占用的挂载点 → 拒绝", False, "静默覆盖了那张图")
            except Exception as exc:  # noqa: BLE001
                check("挂到已占用的挂载点 → 拒绝（不是静默覆盖）",
                      "已经挂了一张图" in str(exc), str(exc))
            it3.refresh_from_db()
            check("被拒绝后两张图都还在",
                  len(it3.raw_segment["figures"]) == 2)

            print("\n【G05 · 撤销自动拆分也记】")
            it4 = _mk_item(b, seq=4, stem="第四题",
                           figs=[{"asset_id": 9121, "attach_point": "OPTION_A",
                                  "ref_attached": False}])
            raw4 = dict(it4.raw_segment)
            raw4["auto_splits"] = [{
                "source_figure_ref": "ref-1", "source_asset_id": 9120,
                "page": 1, "bbox": [0, 0, 1, 1],
                "attach_point_original": "OPTIONS",
                "blocks": [{"asset_id": 9121}],
            }]
            it4.raw_segment = raw4
            it4.save(update_fields=["raw_segment"])
            n_before = AIFeedback.objects.for_org(org_id).filter(
                business_type=training.TRAIN_BUSINESS_TYPE,
                source=AIFeedbackSource.AUTO).count()
            pipeline.undo_auto_split(org_id=org_id, user=admin,
                                     item_id=it4.id,
                                     source_figure_ref="ref-1")
            check("撤销自动拆分也记一条（自动拆分被否 = 更强的证据）",
                  AIFeedback.objects.for_org(org_id).filter(
                      business_type=training.TRAIN_BUSINESS_TYPE,
                      source=AIFeedbackSource.AUTO).count() == n_before + 1)

            print("\n【G06 · 待复核计数只数 AUTO 且未复核】")
            n_auto_pending = training.pending_review_count(org_id)
            check("待复核条数 > 0（上面造了几条）", n_auto_pending > 0,
                  str(n_auto_pending))
            # ★ MANUAL 不许进这个数：它是老师自己判的，不需要复核
            AIFeedback.objects.create(
                org_id=org_id, task="ocr_question",
                business_type=training.TRAIN_BUSINESS_TYPE,
                business_id=999001, source=AIFeedbackSource.MANUAL,
                action=AIFeedbackAction.MODIFIED,
                reason=FeedbackReason.MISSED, teacher_id=admin.id)
            check("MANUAL 不进待复核（老师判的不需要复核）",
                  training.pending_review_count(org_id) == n_auto_pending,
                  str(training.pending_review_count(org_id)))

            print("\n【G07 · 复核：CONFIRMED 进画像、REJECTED 不进】")
            pend = training.pending_samples(org_id)
            check("待复核列表带题号与 from → to（老师一眼能判）",
                  bool(pend) and pend[0].get("seq") is not None
                  and pend[0].get("from") and pend[0].get("to"), str(pend[:1]))
            ids = [p["id"] for p in pend]
            r_conf = training.review_auto(
                org_id=org_id, feedback_ids=ids[:1], verdict="CONFIRMED")
            check("CONFIRMED 写入成功", r_conf.get("written") == 1, str(r_conf))
            check("复核后不再出现在待复核（数字会落，不是只涨）",
                  training.pending_review_count(org_id) == n_auto_pending - 1)
            in_fix = {f.id for f in training._fix_samples(org_id)}
            check("CONFIRMED 的进了修正样本（画像用得上）",
                  ids[0] in in_fix, str(sorted(in_fix)))
            if len(ids) > 1:
                training.review_auto(org_id=org_id, feedback_ids=ids[1:2],
                                     verdict="REJECTED")
                in_fix2 = {f.id for f in training._fix_samples(org_id)}
                check("REJECTED 的不进修正样本（顺手调整不算判错）",
                      ids[1] not in in_fix2)
            # ★ 未复核的绝对不许进
            AIFeedback.objects.create(
                org_id=org_id, task="ocr_question",
                business_type=training.TRAIN_BUSINESS_TYPE,
                business_id=999002, source=AIFeedbackSource.AUTO,
                review_state="", action=AIFeedbackAction.MODIFIED,
                reason=FeedbackReason.FIGURE_ATTACH, teacher_id=admin.id)
            in_fix3 = {f.id for f in training._fix_samples(org_id)}
            auto_new = AIFeedback.objects.for_org(org_id).filter(
                business_id=999002).first()
            check("未经复核的 AUTO 不进画像（噪声不能当证据）",
                  auto_new is not None and auto_new.id not in in_fix3)
            check("非法 verdict 不写库",
                  training.review_auto(org_id=org_id, feedback_ids=ids,
                                       verdict="MAYBE").get("bad_verdict")
                  is True)

            print("\n【G08 · seg_snapshot 不可变：before 不被后续编辑污染】")
            snap0 = dict(it.source_ref["seg_snapshot"])
            check("快照记的是切题原文",
                  snap0.get("stem_text") == "题干原文", str(snap0.get("stem_text")))
            check("快照含挂载点（FIGURE_ATTACH 的 ground truth）",
                  any(f.get("attach_point") == "STEM"
                      for f in (snap0.get("figures") or [])),
                  str(snap0.get("figures")))
            # ★ 老师改了题干 —— 之后读 baseline，必须还是切题时的原文
            raw = dict(it.raw_segment)
            raw["stem_text"] = "改过的题干"
            it.raw_segment = raw
            it.save(update_fields=["raw_segment"])
            base = training._baseline_of(it)
            check("改了题干之后 baseline 仍是**切题原文**（没被污染）",
                  base.get("stem_text") == "题干原文", str(base.get("stem_text")))
            check("baseline 标了 snapshot=True（可复核）",
                  base.get("snapshot") is True)
            # ★ 存量批次没有快照 → 显式降级，不许拿当前文本冒充
            old = _mk_item(b, seq=9, stem="老批次", figs=[])
            old.source_ref = {"page": 1}
            old.save(update_fields=["source_ref"])
            base_old = training._baseline_of(old)
            check("存量无快照 → snapshot=False（显式降级）",
                  base_old.get("snapshot") is False, str(base_old))
            check("存量无快照时 stem_text **故意留空**（不拿改后文本冒充）",
                  base_old.get("stem_text") == "", str(base_old.get("stem_text")))

            print("\n【G09 · few_shot：ground truth 是挂载点】")
            fb2 = (AIFeedback.objects.for_org(org_id)
                   .filter(business_id=it.id, source=AIFeedbackSource.AUTO)
                   .order_by("-id").first())
            ex = training._figure_few_shot(it, fb2, ["行一", "行二"])
            check("FIGURE_ATTACH 示例能构造出来", ex is not None)
            if ex:
                check("示例的 output 是挂载点 from → to（不是行区间）",
                      ex["output"]["figures"][0].get("attach_point_from") == "STEM"
                      and ex["output"]["figures"][0].get("attach_point_to")
                      == "OPTION_B", str(ex["output"]))
                check("示例的 input 用**快照里**的挂载点（不是老师改后的）",
                      any(f.get("attach_point") == "STEM"
                          for f in ex["input"]["figures"]), str(ex["input"]))
            # ★ 无快照 → 不出示例（拿当前值凑 = 把答案写进题目）
            check("无快照时不出示例（不许拿改后值凑一条）",
                  training._figure_few_shot(old, fb2, ["行一"]) is None)

            transaction.set_rollback(True)
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        check("后端用例自身没有异常", False, f"{type(exc).__name__}: {exc}")

    print("\n【G10 · 前端接线（方案 A）】")
    vue = VIEW_VUE.read_text(encoding="utf-8")
    tv = TRAIN_VUE.read_text(encoding="utf-8")
    ts = API_TS.read_text(encoding="utf-8")
    check("API 有 trainingPending / trainingReview",
          "export async function trainingPending" in ts
          and "export async function trainingReview" in ts)
    check("首页训练入口带「N 条待复核」",
          "切题训练 · {{ trainPending }} 条待复核" in vue)
    check("没有待复核时整块不渲染（规则 1：无数据不占块）",
          'v-if="trainPending > 0"' in vue)
    check("训练页有复核区", "zf-trn__pending" in tv)
    check("复核区两个动作：算判错 / 不算",
          "'CONFIRMED'" in tv and "'REJECTED'" in tv)
    check("训练入口挂在首页任务列表旁（方案 A）",
          "imp__hometraining" in vue)

    print(f"\n通过 {PASSED} 项，失败 {len(FAILS)} 项")
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print(f"  · {f}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
