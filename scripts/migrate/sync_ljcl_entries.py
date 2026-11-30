# -*- coding: utf-8 -*-
"""把《零件测量》知识体系包的更正/补全同步进库。

    python scripts/migrate/sync_ljcl_entries.py            # 预览（默认）
    python scripts/migrate/sync_ljcl_entries.py --apply    # 写库

★★ 为什么不用 `migrate_p3_load.py` 重跑：

   加载器对条目用的是
       `KnowledgeEntry.objects.update_or_create(org, chapter, title=f"{节点名}#{i}")`
   即**按 title 找行**。本次有一处知识点改名（"四种常用方法" → "常用方法"），
   按 title 重跑会：老 title 找不到 → 新建 4 条新条目 → 老 4 条变成孤儿
   （`KnowledgeEntryNode` 还挂着它们）。库里凭空多 4 条重复内容，且**不报错**。

   所以这里按「节点 code + 该节点条目的 id 顺序」定位，title 只当待改属性。
   顺序可靠的前提是：加载器当初就是按 pack 顺序 `enumerate(..., 1)` 建的，
   且这一批条目从未单独增删。

★★ 顺序断言必须有，不能只写在注释里：库里 `entry.id` 顺序与包不一致时，
   `contents[i]` 会盖到**另一条**已存在的内容上——改错了行、字数照样对得上、
   校验器照样 PASS。所以写库前先拿「校核前快照」逐条对齐：库里每条正文
   必须与快照同序号正文**逐字相等**，任何一条不等即整体中止。

不改任何 `QuestionKnowledge`：本次只动「知识库条目正文」与一个节点名，
不涉及知识点归属，题目标签不受影响。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, r"D:\tiku\.devdeps")
sys.path.insert(0, r"D:\tiku\server")

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_DB_PORT", "15433")
os.environ.setdefault("ZF_CACHE", "locmem")

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402
from django.db import transaction  # noqa: E402

from apps.knowledge.models import (  # noqa: E402
    Course, KnowledgeEntry, KnowledgeEntryNode, KnowledgeNode,
)

PACK = Path("docs/教材/零件测量-知识体系包.json")
SNAPSHOT = Path("docs/教材/零件测量-校核前快照-20261108.json")
ORG_ID = 1


def _entries_by_code(path: Path) -> dict[str, list[str]]:
    """把知识包摊平成 {知识点编码: [条目正文...]}。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, list[str]] = {}
    for ch in data["chapters"]:
        for t in ch["tasks"]:
            for kn in t["knowledge"]:
                out[kn["code"]] = list(kn["entries"])
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--pack", default=str(PACK))
    ap.add_argument("--snapshot", default=str(SNAPSHOT),
                    help="校核前快照，用于写库前的顺序对齐断言")
    ap.add_argument("--skip-order-check", action="store_true",
                    help="仅当快照缺失时才可用；跳过顺序断言属高风险操作")
    args = ap.parse_args()

    db = settings.DATABASES["default"]
    print(f"[ENV] DB={db['ENGINE'].split('.')[-1]}:{db['HOST']}:{db['PORT']}/{db['NAME']}")

    pack = json.loads(Path(args.pack).read_text(encoding="utf-8"))
    course = Course.objects.filter(code=pack["course"]["code"], org_id=ORG_ID).first()
    assert course is not None, "课程不存在，先跑 migrate_p3_load.py"
    print(f"课程 {course.code} {course.name} id={course.id}")

    # ── 顺序对齐基准：快照（= 写库前库内应有的样子）──
    old: dict[str, list[str]] = {}
    if not args.skip_order_check:
        snap_path = Path(args.snapshot)
        assert snap_path.exists(), (
            f"快照不存在：{snap_path}。没有它就无法证明库里条目顺序与包一致，"
            f"加 --skip-order-check 可强行跳过（风险自负）")
        old = _entries_by_code(snap_path)
        print(f"快照 {snap_path.name}：{len(old)} 点 / "
              f"{sum(len(v) for v in old.values())} 条（顺序基准）")
    else:
        print("⚠ 已跳过顺序断言（--skip-order-check）")

    packs: list[tuple[dict, list[str]]] = []
    for ch in pack["chapters"]:
        for t in ch["tasks"]:
            for kn in t["knowledge"]:
                packs.append((kn, list(kn["entries"])))

    # ── 前置断言：节点集合一致 ──
    codes_pack = {kn["code"] for kn, _ in packs}
    codes_db = set(
        KnowledgeNode.objects.filter(course=course, deleted_at__isnull=True)
        .values_list("code", flat=True)
    )
    missing = sorted(codes_pack - codes_db)
    extra = sorted(codes_db - codes_pack)
    assert not missing, f"库中缺节点 {len(missing)}：{missing[:5]}"
    assert not extra, f"库中多出节点 {len(extra)}：{extra[:5]}"

    rename_cnt = upd_cnt = add_cnt = 0
    plans: list[tuple] = []

    for kn, contents in packs:
        node = KnowledgeNode.objects.get(code=kn["code"])
        links = list(
            KnowledgeEntryNode.objects.filter(node=node)
            .select_related("entry").order_by("entry__id")
        )
        entries = [l.entry for l in links]

        # 「加条目」之前库里的条数 = 包里的条数（本次只增不删）
        assert len(entries) <= len(contents), (
            f"{kn['code']} 库里 {len(entries)} 条 > 包里 {len(contents)} 条："
            f"包里有条目被删掉了，本脚本不支持删除，请人工处理")
        # 顺序断言：库内已有条目必须与快照同序号逐字相等，否则定位会改错行
        #   ★ 允许 len(entries) == len(contents)（本脚本重跑过一次的情形）：
        #     此时前 len(base) 条仍须与快照一致，多出来的是本脚本自己加的。
        if not args.skip_order_check:
            base = old.get(kn["code"])
            assert base is not None, f"{kn['code']} 不在快照里，无法核对顺序"
            assert len(entries) in (len(base), len(contents)), (
                f"{kn['code']} 快照 {len(base)} 条 / 包里 {len(contents)} 条 / "
                f"库里 {len(entries)} 条：条数组合无法解释，顺序不可信")
            # i 从 1 起便于和人看的序号对齐，索引时必须减 1
            for i, (e, b) in enumerate(zip(entries, base), 1):
                assert e.content in (b, contents[i - 1]), (
                    f"{kn['code']}#{i} 库内正文既不是快照原文、也不是包内新文（多为顺序错位）：\n"
                    f"  库：{e.content[:60]}\n"
                    f"  照：{b[:60]}\n"
                    f"  包：{contents[i - 1][:60]}")

        if node.name != kn["name"]:
            rename_cnt += 1
            plans.append(("rename", node, kn["name"], entries))

        for i, e in enumerate(entries):
            if e.content != contents[i]:
                upd_cnt += 1
                plans.append(("update", e, contents[i], None))
        for i in range(len(entries), len(contents)):
            add_cnt += 1
            plans.append(("add", node, (i, contents[i], len(contents)), None))

    print(f"\n节点改名 {rename_cnt} 个 / 正文更新 {upd_cnt} 条 / 新增条目 {add_cnt} 条")

    print("\n── 明细 ──")
    for kind, obj, payload, extra in plans:
        if kind == "rename":
            print(f"[RENAME] {obj.code}  「{obj.name}」→「{payload}」"
                  f"（连带 {len(extra)} 条 title）")
        elif kind == "update":
            print(f"[UPDATE] {obj.id:>5} {obj.title!r}")
            print(f"         - {obj.content}")
            print(f"         + {payload}")
        else:
            idx, text, total = payload
            print(f"[ADD]    {obj.code} #{idx + 1}/{total}  {text}")

    if not args.apply:
        print("\n（预览模式，未写库；加 --apply 生效）")
        return 0
    if not plans:
        print("\n库与包已一致，无需改动。")
        return 0

    with transaction.atomic():
        # ① 改名（先改节点，再统一刷 title，避免中途出现新旧混排）
        for kind, obj, payload, extra in plans:
            if kind != "rename":
                continue
            obj.name = payload
            obj.save(update_fields=["name", "updated_at"])
            # 该节点的 title 一律按「新名#序号」重写
            node_entries = list(
                KnowledgeEntryNode.objects.filter(node=obj)
                .select_related("entry").order_by("entry__id")
            )
            for i, l in enumerate(node_entries, 1):
                l.entry.title = f"{payload}#{i}"
                l.entry.save(update_fields=["title", "updated_at"])

        # ② 正文更新
        for kind, obj, payload, extra in plans:
            if kind != "update":
                continue
            obj.content = payload
            obj.save(update_fields=["content", "updated_at"])

        # ③ 新增条目 + 关联
        for kind, obj, payload, extra in plans:
            if kind != "add":
                continue
            idx, text, total = payload
            node = obj
            entry = KnowledgeEntry.objects.create(
                org_id=ORG_ID,
                course=course,
                chapter=node.task.chapter if node.task else None,
                title=f"{node.name}#{idx + 1}",
                content=text,
                entry_type="CONCEPT",
                source_type="TEACHER_INPUT",
                source_ref=f"知识点清单/{node.code}",
                status="ACTIVE",
            )
            KnowledgeEntryNode.objects.create(
                org_id=ORG_ID, entry=entry, node=node, weight=1.0, source="TEACHER",
            )
    print(f"\n已写库：改名 {rename_cnt} / 更新 {upd_cnt} / 新增 {add_cnt}")

    # ── 事后自检：库与包逐条相等 ──
    bad = 0
    for kn, contents in packs:
        node = KnowledgeNode.objects.get(code=kn["code"])
        assert node.name == kn["name"], f"{kn['code']} 节点名未同步"
        entries = [l.entry for l in
                   KnowledgeEntryNode.objects.filter(node=node)
                   .select_related("entry").order_by("entry__id")]
        if len(entries) != len(contents):
            print(f"  ✗ {kn['code']} 条数 {len(entries)} != {len(contents)}")
            bad += 1
            continue
        for i, (e, c) in enumerate(zip(entries, contents), 1):
            if e.content != c:
                print(f"  ✗ {kn['code']}#{i} 正文不一致")
                bad += 1
            if e.title != f"{kn['name']}#{i}":
                print(f"  ✗ {kn['code']}#{i} title={e.title!r} 期望 {kn['name']}#{i}")
                bad += 1
    print(f"自检：不一致 {bad} 处")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
