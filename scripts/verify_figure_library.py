"""图库最小可用（P2）· 真库验收。

═══════════════════════════════════════════════════════════════════════
为什么需要这个脚本
═══════════════════════════════════════════════════════════════════════

单测（`apps/figure/tests/test_figure_library.py`）跑在 Django 层，它证明的是
「Django 认为该拦」。但图库有三件事只有**真库**能证明：

  1. 五张表真的建出来了（迁移落没落地，`makemigrations --check` 看不出来）
  2. CHECK 约束是 **PG 在拦**，不是只有 `full_clean()` 在拦
     —— `.update()` / 裸 SQL 绕过 `full_clean`，若约束只在 Python 层，
     一条错误的 UPDATE 就能把「正解标了错误类型」写进库
  3. 跨机构隔离在真实数据上成立

出口判据（全部机器可判定）：

    5 张表存在；PG 拒写非法复杂度 / 正解带错误类型；
    1 正 3 错才 is_complete；不足 4 张时 build 抛 FIGURE_FAMILY_INCOMPLETE；
    A 位是正解；选项组翻出 OPTION_A~D；
    标注坐标为像素时被拒；跨机构入族被拒、检索不串校。

═══════════════════════════════════════════════════════════════════════
零残留
═══════════════════════════════════════════════════════════════════════

整段包在 `transaction.atomic()` 里，跑完抛 `_ForcedRollback` 整体回滚。
★ 不按名字/前缀清理既有实体——库里是真实题库，误伤就是数据事故。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")
os.environ.setdefault("ZF_CACHE", "locmem")

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

from django.core.exceptions import ValidationError  # noqa: E402
from django.db import IntegrityError, connection, transaction  # noqa: E402

from apps.common.constants import AssetKind  # noqa: E402
from apps.common.exceptions import ErrorCode, ZfError  # noqa: E402
from apps.figure.models import (  # noqa: E402
    Arrangement,
    DefectKind,
    FamilyRole,
    FigureAsset,
    FigureFamily,
    LifecycleStatus,
    ViewKind,
)
from apps.figure.selectors import FigureLibrary, FigureSearchInput  # noqa: E402
from apps.figure.services import (  # noqa: E402
    FigureAnnotationService,
    FigureAssetService,
    FigureFamilyService,
    FigureOptionSetService,
)
from apps.knowledge.models import Course, KnowledgeNode  # noqa: E402
from apps.media.models import Asset  # noqa: E402
from apps.org.models import Org, OrgType  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []


class _ForcedRollback(Exception):
    """断言跑完后强制回滚，保证零残留。"""


def check(name: str, ok: bool, detail: str = "") -> None:
    (PASS if ok else FAIL).append(name)
    print(f"  {'[OK]  ' if ok else '[FAIL]'} {name}" + (f"  —— {detail}" if detail else ""))


# ══════════════════════════════════════════════════════════════
#  夹具（全部自建，跑完回滚）
# ══════════════════════════════════════════════════════════════


class World:
    def __init__(self) -> None:
        self.org = Org.objects.create(name="ZFP2 图库自检", type=OrgType.SCHOOL)
        self.other = Org.objects.create(name="ZFP2 他校", type=OrgType.SCHOOL)
        self.course = Course.objects.create(org=self.org, name="机械基础", code="ZFP2JX")
        self.course2 = Course.objects.create(org=self.other, name="机械基础", code="ZFP2JX")
        self.node = KnowledgeNode.objects.create(
            org=self.org, course=self.course, subject="ZFP2JX",
            name="三视图", code="ZFP2JX-K01",
        )
        self.family = FigureFamily(
            org=self.org, course=self.course, name="支架三视图（P2 自检）",
            view_kind=ViewKind.FRONT, subject_shape="简单支架",
            status=LifecycleStatus.ACTIVE,
        )
        self.family.full_clean()
        self.family.save()

    def figure(self, title: str, *, view_kind: str = ViewKind.FRONT,
               org: Org | None = None, course: Course | None = None) -> FigureAsset:
        org = org or self.org
        course = course or self.course
        key = f"zfp2-{org.id}-{title}"
        a = Asset.objects.create(
            org=org, kind=AssetKind.QUESTION_FIGURE, oss_key=key,
            mime="image/png", byte_size=1024, width=800, height=600,
        )
        return FigureAssetService.create(
            org_id=org.id, course_id=course.id, asset_id=a.id, title=title,
            figure_type="THREE_VIEW", view_kind=view_kind,
            status=LifecycleStatus.ACTIVE,
        )

    def fill(self, *, n_correct: int = 1, n_distractor: int = 3) -> None:
        for i in range(n_correct):
            FigureFamilyService.add_member(
                family=self.family, asset=self.figure(f"正解{i}"),
                role=FamilyRole.CORRECT,
            )
        for i in range(n_distractor):
            FigureFamilyService.add_member(
                family=self.family, asset=self.figure(f"干扰{i}"),
                role=FamilyRole.DISTRACTOR, defect_kind=DefectKind.MISSING_LINE,
            )


# ══════════════════════════════════════════════════════════════
#  分组
# ══════════════════════════════════════════════════════════════


def group_a_tables() -> None:
    print("\n【A】五张表在真库里存在")
    want = {
        "figure_asset", "figure_family", "figure_option_set",
        "figure_annotation", "figure_asset_node",
    }
    with connection.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = ANY(%s)",
            [list(want)],
        )
        got = {r[0] for r in cur.fetchall()}
    for t in sorted(want):
        check(f"A· {t} 已建", t in got, "" if t in got else "缺失")
    check("A· 五张表齐全", got == want, f"{len(got)}/5")


def group_b_pg_constraints(world: World) -> None:
    print("\n【B】CHECK 约束是 PG 在拦（不是只有 full_clean）")
    fig = world.figure("约束试验")

    # ★ 用裸 UPDATE 绕过 full_clean：这正是「约束只在 Python 层」会漏掉的路
    try:
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(
                    "UPDATE figure_asset SET complexity = 9 WHERE id = %s", [fig.pk]
                )
        check("B1 复杂度越界被 PG 拒", False, "写进去了 → 约束没落到库")
    except IntegrityError:
        check("B2 复杂度越界被 PG 拒", True, "IntegrityError")

    # 正解带错误类型
    FigureFamilyService.add_member(
        family=world.family, asset=fig, role=FamilyRole.CORRECT
    )
    try:
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute(
                    "UPDATE figure_asset SET defect_kind = %s WHERE id = %s",
                    [DefectKind.MISSING_LINE, fig.pk],
                )
        check("B3 正解带错误类型被 PG 拒", False, "写进去了")
    except IntegrityError:
        check("B4 正解带错误类型被 PG 拒", True, "IntegrityError")

    # 清理这张试验图，避免影响后面的完整性计数
    FigureFamilyService.remove_member(asset=fig)


def group_c_gate(world: World) -> None:
    print("\n【C】不够 1 正 3 错就不能出题")
    state = FigureFamilyService.completeness(family=world.family)
    check("C1 空族 is_complete=False", state["is_complete"] is False,
          ",".join(state["missing"]))
    check("C2 missing 文案可直接展示",
          any("正确画法" in m for m in state["missing"]),
          str(state["missing"]))

    world.fill(n_correct=1, n_distractor=2)
    check("C3 1 正 2 错仍不完整",
          FigureFamilyService.completeness(family=world.family)["is_complete"] is False)

    try:
        FigureOptionSetService.build(family=world.family)
        check("C4 不足 4 张时 build 抛错", False, "居然建出来了")
    except ZfError as exc:
        check("C5 不足 4 张时 build 抛 FIGURE_FAMILY_INCOMPLETE",
              exc.zf_code == ErrorCode.FIGURE_FAMILY_INCOMPLETE, exc.zf_code)

    FigureFamilyService.add_member(
        family=world.family, asset=world.figure("干扰补齐"),
        role=FamilyRole.DISTRACTOR, defect_kind=DefectKind.WRONG_VIEW,
    )
    check("C6 补齐第 3 张干扰后 is_complete=True",
          FigureFamilyService.completeness(family=world.family)["is_complete"] is True)


def group_d_option_set(world: World) -> None:
    print("\n【D】选项组 → OPTION_A~D")
    obj = FigureOptionSetService.build(family=world.family, arrangement=Arrangement.FIXED)
    labels = [s["label"] for s in obj.slots]
    check("D1 四个槽位 A~D", labels == ["A", "B", "C", "D"], str(labels))

    correct_id = (
        FigureAsset.objects.for_org(world.org.id)
        .filter(family=world.family, family_role=FamilyRole.CORRECT)
        .values_list("id", flat=True)
        .first()
    )
    check("D2 A 位是正解", obj.slots[0]["figure_id"] == correct_id,
          f"A={obj.slots[0]['figure_id']} 正解={correct_id}")

    rows = FigureOptionSetService.slots_to_question_images(
        option_set=obj, question_id=0)
    check("D3 翻出 4 行 QuestionImage 参数", len(rows) == 4, str(len(rows)))
    check("D4 挂载点是 OPTION_A~D",
          [r["attach_point"] for r in rows]
          == ["OPTION_A", "OPTION_B", "OPTION_C", "OPTION_D"],
          str([r["attach_point"] for r in rows]))


def group_e_annotation(world: World) -> None:
    print("\n【E】标注坐标必须归一化")
    fig = world.figure("标注试验")
    anno = FigureAnnotationService.upsert(
        figure=fig, name="标 AB",
        points=[{"label": "A", "x": 0.32, "y": 0.45}, {"label": "B", "x": 0.7, "y": 0.5}],
    )
    check("E1 归一化坐标可存", len(anno.points) == 2)

    try:
        FigureAnnotationService.upsert(
            figure=fig, name="像素坐标", points=[{"label": "A", "x": 320, "y": 450}])
        check("E2 像素坐标被拒", False, "存进去了 → 换分辨率会全错位")
    except ValidationError:
        check("E3 像素坐标被拒", True, "ValidationError")

    FigureAnnotationService.upsert(
        figure=fig, name="标 AB", points=[{"label": "A", "x": 0.1, "y": 0.2}])
    check("E4 同名标注是更新不是新增", fig.annotations.count() == 1,
          str(fig.annotations.count()))


def group_f_isolation(world: World) -> None:
    print("\n【F】跨机构隔离")
    alien = world.figure("他校的图", org=world.other, course=world.course2)
    try:
        FigureFamilyService.add_member(
            family=world.family, asset=alien, role=FamilyRole.DISTRACTOR)
        check("F1 跨机构入族被拒", False, "进了族")
    except ZfError as exc:
        check("F2 跨机构入族被拒（ORG_MISMATCH）",
              exc.zf_code == ErrorCode.ORG_MISMATCH, exc.zf_code)

    hits = FigureLibrary.search(org_id=world.org.id, cond=FigureSearchInput())
    check("F3 检索不串校", all(x.org_id == world.org.id for x in hits),
          f"{len(hits)} 条")

    # 族一致性
    axono = world.figure("轴测图", view_kind=ViewKind.AXONO)
    try:
        FigureFamilyService.add_member(
            family=world.family, asset=axono, role=FamilyRole.DISTRACTOR)
        check("F4 不同视图入族被拒", False, "进了族 → 这道四选一题没有唯一答案")
    except ZfError as exc:
        check("F5 不同视图入族被拒（FAMILY_MISMATCH）",
              exc.zf_code == ErrorCode.FIGURE_FAMILY_MISMATCH, exc.zf_code)


def group_g_candidates(world: World) -> None:
    print("\n【G】出题可选项只列完整族")
    half = FigureFamily(
        org=world.org, course=world.course, name="半成品族（P2 自检）",
        view_kind=ViewKind.FRONT, subject_shape="简单支架",
        status=LifecycleStatus.ACTIVE,
    )
    half.full_clean()
    half.save()
    for i in range(2):
        FigureFamilyService.add_member(
            family=half, asset=world.figure(f"半成品{i}"),
            role=FamilyRole.CORRECT if i == 0 else FamilyRole.DISTRACTOR,
            defect_kind="" if i == 0 else DefectKind.ALIGNMENT,
        )

    names = {r["name"] for r in FigureLibrary.family_candidates(org_id=world.org.id)}
    check("G1 完整族出现在可选项", world.family.name in names)
    check("G2 半成品族不出现在可选项", half.name not in names, str(sorted(names)))

    detail = FigureLibrary.family_detail(org_id=world.org.id, family_id=half.pk)
    check("G3 详情仍能看半成品（知道补什么）",
          detail is not None and detail["completeness"]["is_complete"] is False)


def group_h_edit_surfaces(world: World) -> None:
    """前端真正会用到的五个写入口（P2 前端开工时补齐的后端能力）。

    ★★ 为什么这些必须进验收：它们全都是「少了会静默出错」的那一类 ——
      没有 GET 节点，老师看不见已挂的知识点（挂三遍都不报错）；
      没有 PATCH 成员，改角色只能「先摘再加」，中间那一刻族是不完整的；
      删族不判 `FigureOptionSet`（PROTECT），用户点删除会拿到 500。
    """
    print("\n【H】编辑入口：节点挂载 / 成员改角色 / 删族 / 删标注")
    from apps.figure.serializers import FigureAssetSerializer

    fig = world.figure("H 用例底图")
    detail = FigureAssetSerializer(fig).data
    check(
        "H1 底图输出带原图尺寸与字节数（前端据此占位）",
        detail["width"] == 800 and detail["height"] == 600 and detail["byte_size"] == 1024,
        f"width={detail['width']} height={detail['height']} byte={detail['byte_size']}",
    )

    # ── 课程筛选 ──
    hits = FigureLibrary.search(
        org_id=world.org.id,
        cond=FigureSearchInput(course_id=world.course.id, keyword="H 用例底图"),
    )
    miss = FigureLibrary.search(
        org_id=world.org.id,
        cond=FigureSearchInput(course_id=world.course.id + 99999, keyword="H 用例底图"),
    )
    check("H2 按课程筛选生效", len(hits) == 1 and len(miss) == 0, f"{len(hits)}/{len(miss)}")

    # ── 节点挂载：查 / 摘 ──
    FigureAssetService.attach_node(asset=fig, node_id=world.node.id)
    links = list(fig.node_links.select_related("knowledge_node"))
    check(
        "H3 挂载后能读回（否则界面看不见已挂的知识点）",
        len(links) == 1 and links[0].knowledge_node.code == world.node.code,
        str([x.knowledge_node.code for x in links]),
    )
    n1 = FigureAssetService.detach_node(asset=fig, node_id=world.node.id)
    n2 = FigureAssetService.detach_node(asset=fig, node_id=world.node.id)
    check("H4 摘除生效且幂等", n1 == 1 and n2 == 0, f"第一次 {n1} 行，第二次 {n2} 行")

    # ── 成员改角色：正解必须自动清掉错误类型（DB 有 CHECK） ──
    dis = world.figure("H 干扰转正解")
    FigureFamilyService.add_member(
        family=world.family, asset=dis,
        role=FamilyRole.DISTRACTOR, defect_kind=DefectKind.MISSING_LINE,
    )
    # ★ 换正解必须两步：先把原正解降为干扰，再把新的升为正解。
    #   （一个族只能有一张正解 —— 见 H9）
    old_correct = world.family.assets.filter(
        family_role=FamilyRole.CORRECT, deleted_at__isnull=True
    ).first()
    FigureFamilyService.update_member(
        family=world.family,
        asset=old_correct,
        role=FamilyRole.DISTRACTOR,
        defect_kind=DefectKind.ALIGNMENT,
    )
    try:
        FigureFamilyService.update_member(
            family=world.family, asset=dis, role=FamilyRole.CORRECT
        )
        dis.refresh_from_db()
        check(
            "H5 干扰转正解时错误类型被自动清空（DB CHECK 不炸）",
            dis.family_role == FamilyRole.CORRECT and dis.defect_kind == "",
            f"role={dis.family_role} defect={dis.defect_kind!r}",
        )
    except IntegrityError:
        check(
            "H5 干扰转正解时错误类型被自动清空（DB CHECK 不炸）",
            False,
            "IntegrityError → 用户点「设为正确答案」会拿到 500",
        )

    # ── 一个族只能有一张正解 ──
    dup = FigureFamily(
        org=world.org, course=world.course, name="双正解自检（P2 自检）",
        view_kind=ViewKind.SECTION, subject_shape="简单支架",
        status=LifecycleStatus.ACTIVE,
    )
    dup.full_clean()
    dup.save()
    FigureFamilyService.add_member(
        family=dup,
        asset=world.figure("正解甲", view_kind=ViewKind.SECTION),
        role=FamilyRole.CORRECT,
    )
    try:
        FigureFamilyService.add_member(
            family=dup,
            asset=world.figure("正解乙", view_kind=ViewKind.SECTION),
            role=FamilyRole.CORRECT,
        )
        check(
            "H6 族内第二张正解被拒",
            False,
            "加进去了 → 出题时会有两个正确答案，学生选哪个都可能被判错",
        )
    except ZfError as exc:
        check(
            "H6 族内第二张正解被拒（提示先降为干扰）",
            "唯一解" in str(exc.detail or ""),
            str(exc.detail or exc.zf_code)[:60],
        )

    # ── 删族：有选项组时必须拒绝 ──
    used = FigureFamily(
        org=world.org, course=world.course, name="已被出题用过的族（P2 自检）",
        view_kind=ViewKind.LEFT, subject_shape="简单支架",
        status=LifecycleStatus.ACTIVE,
    )
    used.full_clean()
    used.save()
    for i, role in enumerate(
        [FamilyRole.CORRECT] + [FamilyRole.DISTRACTOR] * 3
    ):
        FigureFamilyService.add_member(
            family=used, asset=world.figure(f"已用{i}", view_kind=ViewKind.LEFT),
            role=role,
            defect_kind="" if role == FamilyRole.CORRECT else DefectKind.ALIGNMENT,
        )
    FigureOptionSetService.build(family=used)
    try:
        FigureFamilyService.delete(family=used)
        check("H7 已被出题用过的族不许删", False, "删掉了 → 题目会指向不存在的族")
    except ZfError as exc:
        msg = str(exc.detail or "")
        check(
            "H7 已被出题用过的族不许删（提示改归档）",
            "归档" in msg,
            msg or exc.zf_code,
        )

    # ── 删族：空族删除要把成员解绑（不是留孤儿） ──
    drop = FigureFamily(
        org=world.org, course=world.course, name="待删族（P2 自检）",
        view_kind=ViewKind.TOP, subject_shape="简单支架",
        status=LifecycleStatus.ACTIVE,
    )
    drop.full_clean()
    drop.save()
    one = world.figure("待删族成员", view_kind=ViewKind.TOP)
    FigureFamilyService.add_member(family=drop, asset=one, role=FamilyRole.CORRECT)
    released = FigureFamilyService.delete(family=drop)
    one.refresh_from_db()
    check(
        "H8 删族释放成员（图变回普通底图，不留孤儿角色）",
        released == 1 and one.family_id is None and one.family_role == "",
        f"released={released} family={one.family_id} role={one.family_role!r}",
    )

    # ── 删标注：必须带图过滤，不能按 id 乱删 ──
    f1 = world.figure("H 标注图一")
    f2 = world.figure("H 标注图二")
    a1 = FigureAnnotationService.upsert(
        figure=f1, name="方案A", points=[{"label": "A", "x": 0.1, "y": 0.2}]
    )
    FigureAnnotationService.upsert(
        figure=f2, name="方案B", points=[{"label": "B", "x": 0.3, "y": 0.4}]
    )
    wrong = FigureAnnotationService.delete(figure=f2, annotation_id=a1.pk)
    survived = f1.annotations.filter(pk=a1.pk).exists()
    check(
        "H9 删标注必须带图过滤（传错 id 不会删掉别的图的标注）",
        wrong == 0 and survived,
        f"误删 {wrong} 行；原标注还在={survived}",
    )


def _run(world: World) -> None:
    group_a_tables()
    group_b_pg_constraints(world)
    group_c_gate(world)
    group_d_option_set(world)
    group_e_annotation(world)
    group_f_isolation(world)
    group_g_candidates(world)
    group_h_edit_surfaces(world)


def main() -> int:
    try:
        with transaction.atomic():
            world = World()
            _run(world)
            # ★ 显式标记回滚，再抛异常退出 atomic。
            #   两者同向：`set_rollback(True)` 是「即使不抛也要回滚」的声明，
            #   `_ForcedRollback` 负责跳过下面的正常收尾。
            #   ★ 顺带满足 `verify_api_contracts` 的静态判据（它只认
            #   `finally:` 或 `set_rollback(True)` + `atomic()`）；
            #     只写 `_ForcedRollback` 会被判成「无清理保证」——这条是我
            #     第一次跑全量时真被卡住的地方。
            transaction.set_rollback(True)
            raise _ForcedRollback
    except _ForcedRollback:
        print("\n（事务已回滚：构造数据未提交，零残留）")
    except Exception as exc:  # noqa: BLE001
        FAIL.append(f"脚本异常：{exc}")
        print(f"\n[FAIL] 脚本异常：{exc}")
        import traceback

        traceback.print_exc()

    print("\n" + "=" * 72)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    print("=" * 72)
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print(f"  ✗ {f}")
        return 1
    print("  ✓ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
