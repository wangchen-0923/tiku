"""清理 `e_exam_entry.mjs` 真机验收留下的行（按**精确 id / 本次唯一卷名**）。

★ 为什么需要它：真机脚本第 9 步调的那个 `DELETE /exams/papers/{id}/`
  **是软删** —— `ExamPaperService.remove()` 的注释写着「软删，可恢复」，
  行还在库里；`exam_item` 更是明说「随 paper 一起留着」。
  ingest 批次则连删除接口都没有。
  于是每跑一次真机验证，库里就多：1 条软删卷 + 1 道卷内题 + 1 个 MANUAL 批次
  + 若干页图资源。跑十次就是十条，而且**一直不报错**。
  （2026-10-28 手工清过 7 条软删「PW 验收卷」33/34/35/44/52/80/92 —— 就是它攒的。）

★ 纪律（与 `cleanup_manual_batches.py` 同一条）：
  只删**命令行点名的 id**，或**本次运行生成的那个唯一卷名**。
  不做 `filter(title__startswith="PW 验收卷").delete()` 这种条件扫描 ——
  那样会把以后真实录入的卷一起删掉，而且删的时候一声不响。

用法：
    python scripts/cleanup_pw_exam_entry.py --paper-id 33 --batch-id 489
    python scripts/cleanup_pw_exam_entry.py --title "PW 验收卷 123456"
      ↑ 卷刚建成就崩、拿不到 id 时用这条；卷名带毫秒戳，
        库里不可能存在第二次，所以按名字找也是严格可归属的。

退出码：0 = 清干净了（或本来就没有）；1 = 还有残留（输出里逐条列）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "scripts"))
# ★ 把 `.devdeps` 也放进 sys.path：本项目的依赖（django / PIL / argon2 …）都在
#   那里，而不是装在解释器全局。这样 `python scripts/cleanup_pw_exam_entry.py ...`
#   不必先 export PYTHONPATH —— 真机脚本 teardown 就是这么调的，
#   少一个「必须记得设的环境变量」就少一次「清理没跑成、只多一行 FAIL」。
#   ★ 但解释器本身仍必须是 cp312：`.devdeps` 里的扩展全是 cp312 二进制，
#     用 3.13/3.14 会表现成「argon2/PIL/cv2 全缺」——那是解释器用错了。
_DEPS = ROOT / ".devdeps"
if _DEPS.is_dir():
    sys.path.insert(0, str(_DEPS))
import os  # noqa: E402

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

import django  # noqa: E402

django.setup()


def _papers_by_args(paper_id: int, title: str) -> list:
    """按点名 id 或唯一卷名取卷（**含已软删的**）。

    ★ `_base_manager` 而不是 `objects`：软删过的卷在默认 Manager 下看不见,
      而这里要清的恰恰是软删过的那一条 —— 用 `objects` 会「什么也没找到」
      然后以一个漂亮的退出码 0 结束，那是最坏的一种结果。
    """
    from apps.exam.models import ExamPaper

    base = ExamPaper._base_manager.all()
    if paper_id:
        return list(base.filter(pk=paper_id))
    if title:
        return list(base.filter(title=title))
    return []


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="清理 e_exam_entry.mjs 留下的卷 / 卷内题 / 批次")
    ap.add_argument("--paper-id", type=int, default=0, help="试卷 id（第 9 步查到的那个）")
    ap.add_argument("--batch-id", type=int, default=0, help="ingest 批次 id（上传响应里的 batch_id）")
    ap.add_argument("--title", default="", help="卷名（拿不到 id 时的备用锚点，须唯一）")
    args = ap.parse_args(argv)

    from apps.exam.models import ExamItem, ExamPaper

    if not (args.paper_id or args.title or args.batch_id):
        print("没有指定任何要清理的对象（--paper-id / --title / --batch-id 至少给一个）")
        return 1

    residue: list[str] = []
    cleaned: list[tuple[int, str]] = []      # (paper_id, title) —— **删之前**记下

    # ── 1. 卷 + 卷内题 ──────────────────────────────────────
    papers = _papers_by_args(args.paper_id, args.title)
    if not papers:
        print("试卷：不存在（可能上次已清理）")
    elif len(papers) > 1:
        # ★ 按卷名找到多条 = 锚点不唯一。宁可不清，也不能猜着删。
        print(f"试卷：按卷名 {args.title!r} 找到 {len(papers)} 条 —— "
              f"锚点不唯一，**拒绝删除**。请改用 --paper-id 逐条点名。")
        return 1
    else:
        paper = papers[0]
        # ★ 必须在删之前把 id / 卷名摘出来：`hard_delete()` 走 Django 的
        #   `Model.delete()`，它删完会把 `instance.pk` 置成 None
        #   （自检时踩过：打印出来是「试卷 #None」，事后核对也据此查了个空）。
        pid, ptitle = paper.id, paper.title
        cleaned.append((pid, ptitle))
        n_items = ExamItem._base_manager.filter(paper_id=pid).count()
        # 先删卷内题（含 AI 校对建议等从属行的级联），再删卷本身。
        # 顺序反了在 PG 上也能过（DDL 级 CASCADE），但读起来更容易出错。
        deleted_items = ExamItem._base_manager.filter(paper_id=pid).delete()[0]
        deleted_paper = paper.hard_delete()[0]
        print(f"试卷 #{pid}（{ptitle}）：已硬删（卷内题 {n_items} 道，"
              f"共删 {deleted_items + deleted_paper} 行）")

    # ── 2. ingest 批次 + 页图资源 ───────────────────────────
    if args.batch_id:
        from cleanup_manual_batches import main as cleanup_batches

        code = cleanup_batches([args.batch_id])
        # 那个脚本对「不存在」返回 0、对「不是 MANUAL 批次」返回 0（跳过），
        # 只有「没给 id」才返回 1 —— 这里只按它的输出继续核对，不叠加退出码。
        if code:
            residue.append(f"批次 {args.batch_id}：清理脚本返回 {code}")
    else:
        print("批次：未指定 --batch-id，跳过（脚本输出里会打印 batch_id）")

    # ── 3. 事后核对：真的没有了吗 ───────────────────────────
    print("── 事后核对（`_base_manager`，含软删）──")
    for pid, ptitle in cleaned:
        if ExamPaper._base_manager.filter(pk=pid).exists():
            residue.append(f"exam_paper 残留 #{pid}")
        if ExamItem._base_manager.filter(paper_id=pid).exists():
            residue.append(f"exam_item 残留（paper #{pid}）")
        print(f"  卷 #{pid}（{ptitle}）/ 其卷内题：已核对")
    if args.title and not cleaned:
        left = ExamPaper._base_manager.filter(title=args.title).count()
        if left:
            residue.append(f"按卷名 {args.title!r} 仍有 {left} 条")
    if args.batch_id:
        from apps.ingest.models import IngestBatch

        if IngestBatch._base_manager.filter(pk=args.batch_id).exists():
            residue.append(f"ingest_batch 残留 #{args.batch_id}")

    if residue:
        print("★ 仍有残留：")
        for r in residue:
            print(f"    · {r}")
        return 1

    print("干净：点名的对象一条都没留。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        # ★ 这里专门接一次「连不上库」：不接的话报出来的是
        #   `password authentication failed for user "zhifou"`，
        #   而这句在本项目里**几乎总是端口不对**（settings 里 `ZF_DB_PORT`
        #   缺省是 5432，本项目的容器在 15433）。照着那句话去改密码只会越走越远。
        from django.db.utils import OperationalError

        if isinstance(exc, OperationalError):
            print(f"★ 连不上数据库：{exc}")
            print("  ★ 先核端口再谈密码：本项目容器是 127.0.0.1:15433，"
                  "而 `ZF_DB_PORT` 缺省是 5432。")
            print("  ★ 正确的一次性命令（Git Bash）：")
            print('    PYTHONPATH="D:/tiku/.devdeps;D:/tiku/server" '
                  'ZF_DB_ENGINE=postgres ZF_DB_PORT=15433 ZF_DB_HOST=127.0.0.1 '
                  'ZF_DB_NAME=zhifou ZF_DB_USER=zhifou ZF_DB_PASSWORD=zhifou '
                  "ZF_CACHE=locmem python scripts/cleanup_pw_exam_entry.py "
                  "--paper-id N --batch-id M")
            sys.exit(2)
        raise
