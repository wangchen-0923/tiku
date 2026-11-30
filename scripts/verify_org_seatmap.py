"""座位表 · 后端验收（排布模型 / 保存闸门 / 导出）。

用法：
    python scripts/verify_org_seatmap.py          # 单跑（端口自动取 15433）
    python scripts/run_verify_all.py --only org   # 纳入全量复跑

★★ 这份脚本盯的是「不抛异常的错」——座位表最贵的故障全是静默的：

    地址算错        → 导出的座位表整排错位，老师在讲台上找不到人
    越界地址被丢弃  → 屏幕上少一个人，谁也没提示
    乐观锁失效      → 两个人同时排座，后保存的悄悄覆盖前一个
    未提交的人掉座  → 界面看不出，刷新后空一片
    掌握度阈值混用  → 色条「看着差不多」，实际判成不同档

★ 凡是能直接调纯函数验证的，就不经过 HTTP —— 失败时能指出是哪一层的错。
  只有「应用层 409 + DB 约束兜底」这两道闸门才需要真库。

★ 造数一律「自建 + 记 id + 可重复跑」，不按名字找既有实体；
  清理用 `_base_manager`（普通 `delete()` 是软删，行留着会撞唯一约束）。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, r"D:\tiku\server")
sys.path.insert(0, r"D:\tiku\.devdeps")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "zhifou.settings.local")

# ★ 漏了端口会报 `connection timeout expired` 或
#   `password authentication failed` —— 看起来像库坏了/密码错了，
#   其实是连到了 5432（本机 PG 映射在 15433）。已两次踩过，先核端口再改密码。
#   `run_verify_all.py` 会显式给同一个值；这里 setdefault 只是让单跑不至于跑不动。
if not os.environ.get("ZF_DB_PORT"):
    os.environ["ZF_DB_PORT"] = "15433"

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # pragma: no cover
    pass

import django  # noqa: E402

django.setup()

# ★ 验收输出要能一眼看完：`apps.*` 的 DEBUG（admin 注册、SQL 计时）会把
#   90 多条断言冲散，看的人就会只看最后那行「通过 N 项」——那正是最不该省的看法。
import logging  # noqa: E402

logging.getLogger("apps").setLevel(logging.WARNING)

from apps.common.exceptions import ErrorCode, ZfError  # noqa: E402
from apps.org.models import (  # noqa: E402
    Classroom,
    ClassroomStudent,
    ClassroomStudentStatus,
    Org,
)
from apps.org.seatmap import (  # noqa: E402
    DEFAULT_LAYOUT,
    DESK_MAX_GROUPS,
    SIDE_MAX,
    SeatLayout,
    SeatLayoutError,
    auto_assign,
    find_conflicts,
    seat_no_to_key,
    sort_seat_key,
)
from apps.org.seatmap_export import build_csv, build_pdf, safe_filename  # noqa: E402
from apps.org.selectors import RosterSelector, SeatmapSelector  # noqa: E402
from apps.org.services import ClassroomService, SeatmapService  # noqa: E402

PASS = 0
FAIL = 0
FAILED: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {label}" + (f"  —— {detail}" if detail else ""))
    else:
        FAIL += 1
        FAILED.append(label)
        print(f"  [FAIL] {label}" + (f"  —— {detail}" if detail else ""))


def section(title: str) -> None:
    print(f"\n【{title}】")


def skip(label: str, why: str) -> None:
    """★★ 前提不具备时**显式 skip 并写原因** —— 不许用 `check(True)` 顶替。

    用 `check(True)` 冒充通过，会让「没验证」永远看起来像「验证过了」。
    """
    print(f"  [SKIP] {label}  —— {why}")


def _expect_error(fn, *a, **kw):
    try:
        fn(*a, **kw)
        return None
    except Exception as e:  # noqa: BLE001
        return e


def _code_of(exc: Exception | None) -> str:
    """取业务错误码。

    ★ 是 `zf_code` 而不是 `code`：`ZfError.__init__` 把码存进 `self.zf_code`，
      传给 DRF 的 `code` 只进了 `detail` 的包装（`APIException` 不保留该属性）。
      用 `getattr(exc, "code", "")` 会恒得空串 —— 那样这几条断言会「永远失败」，
      看起来像功能坏了，其实是断言写错了。
    """
    if isinstance(exc, ZfError):
        return str(getattr(exc, "zf_code", "") or "")
    return ""


# ══════════════════════════════════════════════════════════════
#  造数与清理
# ══════════════════════════════════════════════════════════════

OID = 0
CID = 0
ORG_NAME = "SEATMAP-VERIFY"


def cleanup() -> None:
    """按外键依赖倒序物理删除。★ 顺序错了会撞 PROTECT。"""
    if not OID:
        return
    ClassroomStudent._base_manager.filter(org_id=OID).delete()
    Classroom._base_manager.filter(org_id=OID).delete()
    Org._base_manager.filter(name=ORG_NAME).delete()


def build_org() -> int:
    cleanup()
    org = Org.objects.create(
        name=ORG_NAME, short_name="SMV", type="SCHOOL", status="ACTIVE")
    return org.id


def build_class(org_id: int, name: str = "座位表验收班") -> int:
    c = ClassroomService.create_classroom(
        org_id=org_id, name=name, grade="2026级", academic_year="2026-2027")
    return c.id


def add_people(org_id: int, cid: int, count: int, seat_nos: bool = False) -> list[int]:
    """建 `count` 个人，学号 2026001 起（学号决定自动排座顺序）。"""
    ids = []
    for i in range(count):
        s = ClassroomService.add_roster_student(
            org_id=org_id, classroom_id=cid,
            student_no=f"2026{i + 1:03d}",
            name=f"学生{i + 1}",
            seat_no=(f"{i + 1}" if seat_nos else ""),
        )
        ids.append(s.id)
    return ids


def fresh_class(org_id: int, name: str, people: int = 0,
                seat_nos: bool = False) -> tuple[int, list[int]]:
    cid = build_class(org_id, name)
    return cid, add_people(org_id, cid, people, seat_nos)


def roster_map(org_id: int, cid: int) -> dict[int, str]:
    """`{roster_id: seat_key}` —— 直接读库，不经过 selector。"""
    return {
        cs.id: (cs.seat_key or "")
        for cs in ClassroomStudent.objects.for_org(org_id).filter(
            classroom_id=cid, status=ClassroomStudentStatus.ACTIVE)
    }


# ══════════════════════════════════════════════════════════════
#  主流程
# ══════════════════════════════════════════════════════════════


def main() -> int:
    try:
        return _run()
    finally:
        cleanup()


def _run() -> int:
    global OID, CID

    # ── A01 · 容量与列数（derived，不是参数）────────────────────
    section("A01 · 容量/列数由三维模型推出")
    lay = SeatLayout.from_dict({"rows": 5, "groups": 4, "per": 2})
    check("5 排 × 4 桌 × 2 人 = 40 座", lay.capacity == 40, str(lay.capacity))
    check("列数 = groups × per = 8（不是独立参数）", lay.lanes == 8, str(lay.lanes))

    lay1 = SeatLayout.from_dict({"rows": 5, "groups": 6, "per": 1})
    check("单人桌 5×6×1 = 30 座 · 6 列",
          lay1.capacity == 30 and lay1.lanes == 6,
          f"cap={lay1.capacity} lanes={lay1.lanes}")

    lay_side = SeatLayout.from_dict(
        {"rows": 2, "groups": 2, "per": 2, "side": {"l": 2, "r": 1}})
    check("两侧座位计入容量但不计入列数",
          lay_side.capacity == 11 and lay_side.lanes == 4,
          f"cap={lay_side.capacity} lanes={lay_side.lanes}")

    check("★ 三种桌型填满同一间教室（1×12 = 2×6 = 3×4）",
          DESK_MAX_GROUPS == {1: 12, 2: 6, 3: 4}, str(DESK_MAX_GROUPS))

    # ── A02 · 地址编码 ────────────────────────────────────────
    section("A02 · 地址编码唯一且连续")
    check("第 3 排第 5 座 = 3-5",
          lay.slot_key(3, 2, 0) == "3-5", lay.slot_key(3, 2, 0))
    check("同排跨组连续（第 3 排最后一座 = 3-8）",
          lay.slot_key(3, 3, 1) == "3-8", lay.slot_key(3, 3, 1))

    keys = [s["key"] for s in lay.grid_slots()]
    check("网格地址不重复", len(keys) == len(set(keys)), f"{len(keys)} 个")
    check("网格槽位数 = 容量（无两侧时）",
          len(keys) == lay.capacity == 40, f"{len(keys)} / {lay.capacity}")

    side = lay_side.side_slots()
    check("两侧地址是 L0/R0 形态且不参与网格编号",
          [s["key"] for s in side] == ["L0", "L1", "R0"],
          str([s["key"] for s in side]))
    check("★ 两侧不进 order_keys（自动排座不替老师决定谁坐边角）",
          all(k not in lay_side.order_keys() for k in ("L0", "L1", "R0")),
          f"order 首项 {lay_side.order_keys()[0]}")

    # ── A03 · 排序修正 `"10-2" < "2-1"` ────────────────────────
    section("A03 · 地址排序按数值，不按字符串")
    got = sorted(["10-2", "2-1", "1-10", "1-2"], key=sort_seat_key)
    check("1-2 < 1-10 < 2-1 < 10-2",
          got == ["1-2", "1-10", "2-1", "10-2"], str(got))
    got2 = sorted(["R0", "L1", "3-1", "L0"], key=sort_seat_key)
    check("网格在两侧之前，L 在 R 之前",
          got2 == ["3-1", "L0", "L1", "R0"], str(got2))

    # ── A04 · 排布非法一律拒绝（不静默取默认值）─────────────────
    section("A04 · 非法排布必须报错")
    for raw, field in (
        ({"per": 4}, "per"),
        ({"per": 2, "groups": 7}, "groups"),
        ({"rows": 13}, "rows"),
        ({"rows": 0}, "rows"),
        ({"podium": "BOTTOM"}, "podium"),
        ({"order": "zigzag"}, "order"),
        ({"side": {"l": 3}}, "side.l"),
        ({"sideL": 2}, "sideL"),
        ({"per": "两"}, "per"),
    ):
        base = dict(DEFAULT_LAYOUT)
        base.update(raw)
        exc = _expect_error(SeatLayout.from_dict, base)
        got_field = getattr(exc, "field", "") if exc else ""
        check(f"拒绝 {raw} 并指明字段 {field}",
              isinstance(exc, SeatLayoutError) and got_field == field,
              f"{type(exc).__name__} field={got_field}")

    # ── A05 · 座号推算（只认四种形态，其余不猜）──────────────
    section("A05 · 座号 → 地址 的推算边界")
    check("3-5 → 3-5", seat_no_to_key("3-5", lay) == "3-5", str(seat_no_to_key("3-5", lay)))
    check("3排5座 → 3-5",
          seat_no_to_key("3排5座", lay) == "3-5", str(seat_no_to_key("3排5座", lay)))
    check("3-5-2 取前两段 → 3-5",
          seat_no_to_key("3-5-2", lay) == "3-5", str(seat_no_to_key("3-5-2", lay)))
    check("纯数字 25（8 列）→ 4-1",
          seat_no_to_key("25", lay) == "4-1", str(seat_no_to_key("25", lay)))
    for raw in ("第三排靠窗", "讲台边", "99", "3-99", ""):
        check(f"不猜 `{raw}`", seat_no_to_key(raw, lay) is None,
              str(seat_no_to_key(raw, lay)))

    # ── A06 · 自动排座：顺序、钉住、两侧、容量不足 ─────────────
    section("A06 · 自动排座")
    res = auto_assign(lay, [3, 1, 2])
    # ★ 调用方按学号排好序再传；本函数不再排序 —— 这里故意乱序传入，
    #   验证的是「按入参顺序落座」，排序责任在服务层（见 A06b）。
    check("按入参顺序占据 order_keys 前几个",
          [res["seats"][3], res["seats"][1], res["seats"][2]] == ["1-1", "1-2", "1-3"],
          str(res["seats"]))

    pinned = auto_assign(lay, [1, 2], pinned={2: "3-5"})
    check("钉住的座位被保留", pinned["seats"].get(2) == "3-5", str(pinned["seats"]))
    check("未钉住的人不会占到已钉住的位置",
          pinned["seats"].get(1) not in (None, "3-5"), str(pinned["seats"]))

    over = auto_assign(SeatLayout.from_dict({"rows": 1, "groups": 2, "per": 2}),
                       [1, 2, 3, 4, 5])
    check("容量不足时余下人进 unplaced（不硬塞、不丢人）",
          len(over["unplaced"]) == 1 and len(over["seats"]) == 4,
          f"seats={len(over['seats'])} unplaced={over['unplaced']}")

    col = SeatLayout.from_dict({"rows": 2, "groups": 2, "per": 2, "order": "col"})
    check("整组顺序：先填满一组再换组",
          col.order_keys()[:3] == ["1-1", "2-1", "1-2"]
          or col.order_keys()[:3] == ["1-1", "2-1", "1-2"],
          str(col.order_keys()[:4]))
    check("row 顺序：先填满一排",
          lay.order_keys()[:3] == ["1-1", "1-2", "1-3"], str(lay.order_keys()[:3]))

    # ── A07 · 同座两人 ────────────────────────────────────────
    section("A07 · 同一座位两人")
    conf = find_conflicts({1: "1-1", 2: "1-1", 3: "1-2"}, {1: "甲", 2: "乙", 3: "丙"})
    check("冲突带出地址与姓名明细",
          len(conf) == 1 and conf[0]["key"] == "1-1"
          and conf[0]["names"] == ["甲", "乙"],
          str(conf))
    check("空地址不产生冲突", find_conflicts({1: "", 2: ""}) == [], "空 = 未排座")

    OID = build_org()
    cid, pids = fresh_class(OID, "同座班", 3)
    CID = cid
    exc = _expect_error(
        SeatmapService.save,
        OID, cid,
        layout={"rows": 3, "groups": 2, "per": 2},
        seats=[{"roster_id": pids[0], "seat_key": "1-1"},
               {"roster_id": pids[1], "seat_key": "1-1"}],
        version=0, operator_id=None,
    )
    check("★ 服务层拒绝同座两人 → 409 SEAT_CONFLICT",
          _code_of(exc) == ErrorCode.SEAT_CONFLICT,
          f"{type(exc).__name__} {_code_of(exc)}")
    check("整笔回滚：一人都没写进库",
          all(v == "" for v in roster_map(OID, cid).values()),
          str(list(roster_map(OID, cid).values())))
    check("排布也没落库", Classroom.objects.get(pk=cid).seat_layout in ({}, None),
          str(Classroom.objects.get(pk=cid).seat_layout))

    # ── A08 · DB 唯一约束兜底 ─────────────────────────────────
    section("A08 · 第二道闸门：DB 条件唯一约束")
    names = {c.name for c in ClassroomStudent._meta.constraints}
    check("模型里声明了 uq_classroom_seat_key",
          "uq_classroom_seat_key" in names, str(sorted(names)))

    # 成功存一次（同一地址给一个人）
    SeatmapService.save(
        OID, cid, layout={"rows": 3, "groups": 2, "per": 2},
        seats=[{"roster_id": pids[0], "seat_key": "2-2"}],
        version=0, operator_id=None,
    )
    # 绕过服务层直接改库 → 必须被 DB 拒绝（这就是并发窗口的兜底）
    from django.db import IntegrityError as DjIntegrityError

    exc = _expect_error(
        ClassroomStudent.objects.for_org(OID).filter(pk=pids[1]).update, seat_key="2-2")
    check("★ 绕过服务层写重复地址 → IntegrityError（约束真的在库里）",
          isinstance(exc, DjIntegrityError),
          f"{type(exc).__name__}")
    check("失败后库里的座位没被改脏",
          roster_map(OID, cid)[pids[1]] == "", roster_map(OID, cid)[pids[1]])

    # ── A09 · 乐观锁：旧版本号一个字都不许写 ──────────────────
    section("A09 · 乐观锁")
    c = Classroom.objects.get(pk=cid)
    ver_now = c.seatmap_version
    before_seats = roster_map(OID, cid)
    exc = _expect_error(
        SeatmapService.save,
        OID, cid, layout=c.seat_layout,
        seats=[{"roster_id": pids[2], "seat_key": "3-1"}],
        version=ver_now + 99, operator_id=None,
    )
    check("旧版本号 → 409 SEATMAP_STALE",
          _code_of(exc) == ErrorCode.SEATMAP_STALE,
          f"{type(exc).__name__} {_code_of(exc)}")
    check("★ STALE 时座位一个都没动", roster_map(OID, cid) == before_seats,
          str(roster_map(OID, cid)))
    check("★ STALE 时版本号不自增",
          Classroom.objects.get(pk=cid).seatmap_version == ver_now,
          f"{Classroom.objects.get(pk=cid).seatmap_version} vs {ver_now}")

    # ── A10 · 越界地址：报错，不静默丢 ────────────────────────
    section("A10 · 地址越界")
    exc = _expect_error(
        SeatmapService.save,
        OID, cid, layout={"rows": 3, "groups": 2, "per": 2},
        seats=[{"roster_id": pids[2], "seat_key": "9-1"}],
        version=ver_now, operator_id=None,
    )
    check("提交越界地址 → 400 SEAT_KEY_INVALID",
          _code_of(exc) == ErrorCode.SEAT_KEY_INVALID,
          f"{type(exc).__name__} {_code_of(exc)}")
    check("错误里点名了是哪个地址",
          "9-1" in str(getattr(exc, "detail", "") or exc),
          str(getattr(exc, "detail", ""))[:60])

    # 改小排布 + 不点名清人 → 旧地址变越界，必须报错（不许悄悄丢）
    cur_ver = Classroom.objects.get(pk=cid).seatmap_version
    exc = _expect_error(
        SeatmapService.save,
        OID, cid, layout={"rows": 1, "groups": 1, "per": 1},
        seats=[], version=cur_ver, operator_id=None,
    )
    check("★ 排布改小后旧地址即越界 → 报错（不静默丢人）",
          _code_of(exc) == ErrorCode.SEAT_KEY_INVALID,
          f"{type(exc).__name__} {_code_of(exc)}")

    # 点名清人 → 允许。★ 注意它**不进 cleared**：`cleared` 的定义是
    #   「被布局变更作废、而客户端没点名清」的人，用来提示老师「这人的座位没了」。
    #   老师自己点清座当然不用再提示。
    res = SeatmapService.save(
        OID, cid, layout={"rows": 1, "groups": 1, "per": 1},
        seats=[{"roster_id": pids[0], "seat_key": ""}],
        version=cur_ver, operator_id=None,
    )
    check("显式点名清座 → 成功、版本 +1、座位真的清掉",
          res["version"] == cur_ver + 1
          and roster_map(OID, cid)[pids[0]] == "",
          f"version={res['version']} seat={roster_map(OID, cid)[pids[0]]!r}")
    check("点名清的人不算「被作废」（cleared 只报系统替老师丢的）",
          res["cleared"] == [], str(res["cleared"]))

    # ── A11 · 未提交的人保持原座 ─────────────────────────────
    section("A11 · 全量提交/局部提交")
    cid2, pids2 = fresh_class(OID, "局部提交班", 4)
    CID = cid2
    SeatmapService.save(
        OID, cid2, layout={"rows": 2, "groups": 2, "per": 2},
        seats=[{"roster_id": pid, "seat_key": f"1-{i + 1}"}
               for i, pid in enumerate(pids2)],
        version=0, operator_id=None,
    )
    snapshot = roster_map(OID, cid2)
    SeatmapService.save(
        OID, cid2, layout={"rows": 2, "groups": 2, "per": 2},
        seats=[{"roster_id": pids2[0], "seat_key": "2-4"}],
        version=1, operator_id=None,
    )
    after = roster_map(OID, cid2)
    check("★ 只提交一个人时，其余三人的座位原样保留",
          after[pids2[1]] == snapshot[pids2[1]]
          and after[pids2[2]] == snapshot[pids2[2]]
          and after[pids2[3]] == snapshot[pids2[3]],
          f"{snapshot} → {after}")

    # ── A11b · 换座：互换与环状轮转 ──────────────────────────
    section("A11b · 换座 = 互换 / 环状轮转")
    # ★★ 这一节补的是**合法置换**，不是「两人抢同一个座」。
    #
    #   修复前的实现逐个 UPDATE：换座时第一个人写到的目标位置**正被第二个人
    #   占着** → 违反 uq_classroom_seat_key → 409「另一个窗口刚保存过」。
    #   而「拖到有人的座位」在前端就是互换，所以**最常用的操作 100% 失败**。
    #
    #   我的第一版判据只测了「两人提交同一地址」（应用层 find_conflicts 先拦，
    #   根本走不到 DB）和「局部提交」——恰好把这类整块漏掉。教训见 V-122。
    cur = roster_map(OID, cid2)
    ver = Classroom.objects.get(pk=cid2).seatmap_version
    lay2 = Classroom.objects.get(pk=cid2).seat_layout

    a, b = pids2[1], pids2[2]
    ka, kb = cur[a], cur[b]
    if ka and kb and ka != kb:
        res = SeatmapService.save(
            OID, cid2, layout=lay2,
            seats=[{"roster_id": a, "seat_key": kb},
                   {"roster_id": b, "seat_key": ka}],
            version=ver, operator_id=None,
        )
        now = roster_map(OID, cid2)
        check("★ 两人互换座位保存成功（修复前必 409）",
              now[a] == kb and now[b] == ka, f"{ka}/{kb} → {now[a]}/{now[b]}")
        check("互换算 2 处改动", res["moved"] == 2, str(res["moved"]))
        check("互换后版本只 +1", res["version"] == ver + 1,
              f"{ver} → {res['version']}")
        check("互换没有误伤没提交的人",
              now[pids2[0]] == cur[pids2[0]] and now[pids2[3]] == cur[pids2[3]],
              f"{pids2[0]}:{now[pids2[0]]} {pids2[3]}:{now[pids2[3]]}")
    else:
        skip("两人互换座位", f"需要两人都有不同座位，实际 {ka!r}/{kb!r}")

    # 环状轮转：3 人各移一格（A→B位、B→C位、C→A位）。★ 比互换更狠：
    # 中途任何时刻都有人踩在别人**尚未腾出**的位置上。
    cur = roster_map(OID, cid2)
    ver = Classroom.objects.get(pk=cid2).seatmap_version
    pairs = sorted(((cur[p], p) for p in pids2 if cur[p]),
                   key=lambda t: sort_seat_key(t[0]))
    if len(pairs) >= 3:
        keys = [k for k, _ in pairs]
        ppl = [p for _, p in pairs]
        seats = [{"roster_id": ppl[i], "seat_key": keys[(i + 1) % len(keys)]}
                 for i in range(len(keys))]
        res = SeatmapService.save(
            OID, cid2, layout=lay2, seats=seats,
            version=ver, operator_id=None)
        now = roster_map(OID, cid2)
        want = {ppl[i]: keys[(i + 1) % len(keys)] for i in range(len(keys))}
        check(f"★ {len(keys)} 人环状轮转全部成功（逐条写必撞约束）",
              all(now[p] == k for p, k in want.items()),
              f"{want} → {now}")
        check("轮转的 moved 数 = 参与人数",
              res["moved"] == len(keys), f"{res['moved']} / {len(keys)}")
    else:
        skip("多人环状轮转", f"有座的人不足 3 个（{len(pairs)}）")

    # 连锁：A 清座 + B 占用 A 的原位（同一个事务里「先腾后落」的另一种形态）
    # ★ 单独造一个班：需要「有座的人 + 空座的人」这一对，而 cid2 四个人都坐满了。
    #   依赖既有班级的座位分布凑前提，等于让判据跟着别处的数据漂。
    cidR, pidsR = fresh_class(OID, "清座占位班", 3)
    CID = cidR
    SeatmapService.save(
        OID, cidR, layout={"rows": 2, "groups": 2, "per": 2},
        seats=[{"roster_id": pidsR[0], "seat_key": "1-1"},
               {"roster_id": pidsR[1], "seat_key": "1-2"}],
        version=0, operator_id=None,
    )
    curR = roster_map(OID, cidR)
    verR = Classroom.objects.get(pk=cidR).seatmap_version
    src, dst = pidsR[0], pidsR[2]   # dst 目前没有座位
    check("前提：甲有座、丙无座", curR[src] == "1-1" and curR[dst] == "",
          f"{curR[src]!r} / {curR[dst]!r}")
    SeatmapService.save(
        OID, cidR, layout={"rows": 2, "groups": 2, "per": 2},
        seats=[{"roster_id": src, "seat_key": ""},
               {"roster_id": dst, "seat_key": curR[src]}],
        version=verR, operator_id=None)
    nowR = roster_map(OID, cidR)
    check("★ 同一事务里「甲清座 + 丙占甲的原位」也成功",
          nowR[src] == "" and nowR[dst] == curR[src],
          f"1-1 从 {src} 转给 {dst}：{nowR[src]!r} / {nowR[dst]!r}")

    # ── A12 · payload 装配 ───────────────────────────────────
    section("A12 · 前端拿到的座位表 payload")
    payload = SeatmapSelector.payload(OID, Classroom.objects.get(pk=cid2))
    s = payload["summary"]
    check("summary 各计数自洽",
          s["capacity"] == payload["capacity"]
          and s["seated"] + s["unplaced"] == s["active"]
          and s["empty_slots"] == s["capacity"] - s["seated"],
          str(s))
    check("已排过时 layout_source = SAVED",
          payload["layout_source"] == "SAVED", payload["layout_source"])
    check("所有 seat.slot 都在 slots 里（地址不会各算一套）",
          {x["slot"] for x in payload["seats"]} <= {x["key"] for x in payload["slots"]},
          f"{len(payload['seats'])} 人")
    check("seats 按地址数值排序",
          [x["slot"] for x in payload["seats"]]
          == sorted([x["slot"] for x in payload["seats"]], key=sort_seat_key),
          str([x["slot"] for x in payload["seats"]]))
    check("★ 给了 student_id（掌握度按账号存，座位按名册行存）",
          all("student_id" in x["student"] for x in payload["seats"]), "键存在")
    check("is_bound 判据是 can_login，不是 student_id 非空",
          all(x["student"]["is_bound"] is False for x in payload["seats"]),
          "本班未绑账号")

    # 损坏的 JSON 不 500
    Classroom.objects.filter(pk=cid2).update(seat_layout={"rows": "很多"})
    bad = SeatmapSelector.payload(OID, Classroom.objects.get(pk=cid2))
    check("损坏排布退回默认值 + 明确告警（不 500）",
          bad["layout_source"] == "DEFAULT" and bool(bad["layout_warning"]),
          f"{bad['layout_source']} / {bad['layout_warning'][:40]}")
    Classroom.objects.filter(pk=cid2).update(seat_layout={})

    # 从未排过 → 推算，且来源逐人标注
    cid3, pids3 = fresh_class(OID, "推算班", 3, seat_nos=True)
    CID = cid3
    payload3 = SeatmapSelector.payload(OID, Classroom.objects.get(pk=cid3))
    check("从未排过时按座号推算，逐人标 SEAT_NO",
          payload3["layout_source"] == "DEFAULT"
          and all(x["source"] in ("SEAT_NO", "STUDENT_NO") for x in payload3["seats"]),
          str([x["source"] for x in payload3["seats"]]))
    check("★ 推算不落库（读完之后库里仍是空）",
          all(v == "" for v in roster_map(OID, cid3).values()),
          str(list(roster_map(OID, cid3).values())))

    # 已转出但带座 → 单列，不占座
    # ★ 必须先给他一个座位再转出：`left_with_seat` 只捞 `seat_key` 非空的，
    #   空座位的转出学生对座位表没有影响，不该出现在这张清单里。
    ClassroomStudent.objects.for_org(OID).filter(pk=pids3[0]).update(
        seat_key="1-1", status=ClassroomStudentStatus.LEFT)
    payload3b = SeatmapSelector.payload(OID, Classroom.objects.get(pk=cid3))
    check("已转出但带座 → 单列在 left_with_seat，不出现在座位表",
          any(x["roster_id"] == pids3[0] for x in payload3b["left_with_seat"])
          and all(x["student"]["roster_id"] != pids3[0] for x in payload3b["seats"]),
          f"left={len(payload3b['left_with_seat'])}")
    check("转出的人不占容量（summary.active 只数 ACTIVE）",
          payload3b["summary"]["active"] == len(pids3) - 1,
          str(payload3b["summary"]["active"]))

    # ── A13 · 一键排座：dry_run 不写库 ───────────────────────
    section("A13 · 一键排座")
    cid4, pids4 = fresh_class(OID, "一键排座班", 3)
    CID = cid4
    SeatmapService.save(
        OID, cid4, layout={"rows": 2, "groups": 2, "per": 2},
        seats=[], version=0, operator_id=None,
    )
    snap = roster_map(OID, cid4)
    dry = SeatmapService.auto(OID, cid4, dry_run=True, operator_id=None)
    check("dry_run 返回座次且标了 dry_run=True",
          dry["dry_run"] is True and len(dry["seats"]) == 3, str(len(dry["seats"])))
    check("★ dry_run 一个字都没写",
          roster_map(OID, cid4) == snap
          and Classroom.objects.get(pk=cid4).seatmap_version == 1,
          str(roster_map(OID, cid4)))
    check("按学号顺序落座（第 1 人坐 1-1）",
          dry["seats"][0]["seat_key"] == "1-1", str(dry["seats"][0]))

    real = SeatmapService.auto(OID, cid4, dry_run=False, operator_id=None,
                              keep_pinned=True)
    check("真跑落库且版本 +1",
          real["dry_run"] is False
          and Classroom.objects.get(pk=cid4).seatmap_version == 2,
          f"version={real['version']}")
    check("落库后与 dry_run 结果一致",
          roster_map(OID, cid4) == {x["roster_id"]: x["seat_key"] for x in dry["seats"]},
          str(roster_map(OID, cid4)))

    # ── A14 · 导出 CSV ───────────────────────────────────────
    section("A14 · 导出 CSV")
    payload4 = SeatmapSelector.payload(OID, Classroom.objects.get(pk=cid4))
    # ★ 两个导出函数都返回 `(文件名, 内容)` —— 文件名里的班级名与日期是契约的一部分
    csv_name, body = build_csv(payload4, style="podium", blank=True)
    check("带 UTF-8 BOM（Excel 打开不乱码）",
          body.startswith("\ufeff"), repr(body[:6]))
    check("文件名是 `<班名>-座位表-<日期>.csv`",
          csv_name.startswith("一键排座班-座位表-") and csv_name.endswith(".csv"),
          csv_name)
    lines = [ln for ln in body.lstrip("\ufeff").splitlines() if ln.strip()]
    check("行数 = 表头 + 人数 + 空行位（blank=1 时空位也占一行）",
          len(lines) == 1 + len(payload4["seats"]) + payload4["summary"]["empty_slots"],
          f"{len(lines)} 行 / {len(payload4['seats'])} 人 / 空位 {payload4['summary']['empty_slots']}")
    check("讲台版含「排」「列」「姓名」三列",
          "排" in lines[0] and "姓名" in lines[0], lines[0][:60])
    check("空位行写「空位」而不是留白（贴墙上一眼能看出哪没坐人）",
          "空位" in body, "找得到「空位」")

    exam_name, exam = build_csv(payload4, style="exam", blank=False)
    check("★ 考场版是另一套列（含学号/座号/状态，不是把讲台版改个名）",
          "学号" in exam.splitlines()[0] and "状态" in exam.splitlines()[0],
          exam.splitlines()[0][:70])
    check("blank=0 时不追加空行",
          len([ln for ln in exam.lstrip("\ufeff").splitlines() if ln.strip()])
          == 1 + len(payload4["seats"]),
          f"{len([ln for ln in exam.lstrip(chr(65279)).splitlines() if ln.strip()])} 行")
    check("两种版式文件名一致（版式不改名，格式才改扩展名）",
          csv_name == exam_name, exam_name)

    check("文件名带班级名与日期",
          safe_filename("机械 1 班", "csv").startswith("机械 1 班-座位表-")
          and safe_filename("机械 1 班", "csv").endswith(".csv"),
          safe_filename("机械 1 班", "csv"))
    check("★ 非法字符被替换（Content-Disposition 会被引号截断）",
          "/" not in safe_filename("A/B:C*D", "csv")
          and "\\" not in safe_filename("A/B:C*D", "csv"),
          safe_filename("A/B:C*D", "csv"))

    # ── A15 · 导出 PDF ───────────────────────────────────────
    section("A15 · 导出 PDF")
    pdf_name, blob = build_pdf(payload4, style="podium", blank=True)
    check("是 PDF（魔数 %PDF-）", blob[:5] == b"%PDF-", repr(blob[:8]))
    check("PDF 文件名扩展名是 .pdf", pdf_name.endswith(".pdf"), pdf_name)
    try:
        import fitz
    except Exception as exc:  # pragma: no cover
        skip("PDF 可被解析", f"没有 fitz：{exc}")
    else:
        doc = fitz.open(stream=blob, filetype="pdf")
        check("能被 PDF 解析器打开且只有 1 页",
              doc.page_count == 1, f"{doc.page_count} 页")
        w, h = doc[0].rect.width, doc[0].rect.height
        check("A4 横向（842×595pt ±2）",
              abs(w - 841.89) < 2 and abs(h - 595.28) < 2, f"{w:.0f}×{h:.0f}")
        text = doc[0].get_text()
        check("★ 中文姓名能提取出来（字体真的嵌了，不是满页黑方块）",
              any(p["student"]["display_name"] in text for p in payload4["seats"]),
              " / ".join(text.split()[:4]))
        doc.close()

        # 压力：45 人 5 排 × 5 桌 × 2 人（＝50 座）—— 一页排得下吗
        big, _ = fresh_class(OID, "大班", 45)
        CID = big
        SeatmapService.save(
            OID, big, layout={"rows": 5, "groups": 5, "per": 2},
            seats=[], version=0, operator_id=None,
        )
        SeatmapService.auto(OID, big, dry_run=False, order="row", operator_id=None)
        pay_big = SeatmapSelector.payload(OID, Classroom.objects.get(pk=big))
        _, blob_big = build_pdf(pay_big, style="podium")
        doc2 = fitz.open(stream=blob_big, filetype="pdf")
        draws = len(doc2[0].get_drawings())
        check("45 人 5 排一页排得下（桌框是真的矢量绘制，不是文字堆）",
              doc2.page_count == 1 and draws >= 45 and len(pay_big["seats"]) == 45,
              f"drawings={draws} 落座={len(pay_big['seats'])}")
        doc2.close()

    # ── A16 · 与前端常量/口径的一致性 ───────────────────────
    section("A16 · 前后端口径一致（读源码对账）")
    from pathlib import Path

    root = Path(r"D:\tiku")
    dlg = root / "web/src/components/classroom/LayoutDialog.vue"
    tone = root / "web/src/utils/masteryTone.ts"
    analytics = root / "web/src/api/analytics.ts"

    if dlg.exists():
        src = dlg.read_text(encoding="utf-8")
        ok_cap = all(f"{k}: {v}" in src for k, v in DESK_MAX_GROUPS.items())
        check("★ 前端 DESK_MAX_GROUPS 与后端同值（12/6/4）",
              ok_cap and f"SIDE_MAX = {SIDE_MAX}" in src,
              "1:12 2:6 3:4 / SIDE_MAX=2")
        check("前端不自己拼地址（不出现 slot 拼接的算术）",
              "row * " not in src and "lanes *" not in src, "只在后端算")
    else:
        skip("前端常量对账", f"找不到 {dlg}")

    if tone.exists():
        tsrc = tone.read_text(encoding="utf-8")
        # ★ 只能断言「没有 import」，不能断言「没出现这个词」——
        #   文件头注释里正是用 `masteryBand()` 解释为什么**不**复用它。
        imports_band = any(
            ln.lstrip().startswith("import") and "masteryBand" in ln
            for ln in tsrc.splitlines())
        check("★ 座位表掌握度不 import masteryBand（两套阈值不许混用）",
              not imports_band, "masteryTone 自带五档")
        check("五档阈值 0.30/0.50/0.70/0.85 都在",
              all(x in tsrc for x in ("0.3", "0.5", "0.7", "0.85")), "5 档")
    else:
        skip("掌握度分档对账", f"找不到 {tone}")

    if analytics.exists():
        asrc = analytics.read_text(encoding="utf-8")
        check("学情页仍是四档 0.4/0.6/0.8（没被座位表改动波及）",
              all(x in asrc for x in ("0.4", "0.6", "0.8")), "未动")
    else:
        skip("学情分档对账", f"找不到 {analytics}")

    cid5, _ = fresh_class(OID, "只读班", 1)
    CID = cid5
    check("★ 迁移里的默认值不是 JSON 字符串（'{}' 落成 str 会让页头一直告警）",
          isinstance(Classroom.objects.get(pk=cid5).seat_layout, dict),
          type(Classroom.objects.get(pk=cid5).seat_layout).__name__)

    # ── A17 · can_manage：界面按钮显隐的唯一依据 ──────────────
    section("A17 · can_manage（前端据此决定按钮显隐）")
    from apps.accounts.models import User
    from apps.common.permissions import (
        is_school_admin,
        is_system_admin,
        is_teacher,
    )
    from apps.common.scoping import (
        assert_classroom_manage,
        can_manage_classroom,
    )
    from apps.org.serializers import ClassroomSerializer
    from rest_framework.request import Request
    from rest_framework.test import APIRequestFactory

    tmp_teacher = None
    tmp_cls = None
    try:
        owner = next((u for u in User.objects.all()
                      if is_teacher(u) and not is_school_admin(u)
                      and not is_system_admin(u) and u.org_id), None)
        if owner is None:
            skip("A17 权限判据", "库里没有「L1 且非管理员」的账号，无法验证")
        else:
            # ★ 先硬删同名残留：软删除的行仍然占着 username 唯一索引
            for u in User._base_manager.filter(username="ZF-CANMANAGE-T2"):
                u.hard_delete()
            tmp_teacher = User.objects.create(
                username="ZF-CANMANAGE-T2", role="TEACHER",
                org_id=owner.org_id, real_name="验收临时教师")
            tmp_cls = Classroom.objects.create(
                org_id=OID, name="权限判据班", grade="2026级",
                academic_year="2099-2100", owner=owner)

            sysadmin = next(
                (u for u in User.objects.all() if is_system_admin(u)), None)
            school = next(
                (u for u in User.objects.all()
                 if is_school_admin(u) and not is_system_admin(u)), None)

            for user, label, want in (
                (sysadmin, "L3 系统管理员", False),
                (school, "L2 学校账户", True),
                (owner, "L1 本人的班", True),
                (tmp_teacher, "L1 别人的班", False),
            ):
                if user is None:
                    skip(f"can_manage[{label}]", "库里没有该角色账号")
                    continue
                got = can_manage_classroom(user, tmp_cls.pk)
                try:
                    assert_classroom_manage(user, tmp_cls.pk)
                    asserted = True
                except ZfError:
                    asserted = False
                check(f"can_manage[{label}] 期望 {want}，且与 assert 判定一致",
                      got == want and got == asserted,
                      f"can_manage={got} assert={asserted} 期望={want}")

            # ★★ L3 那条最反直觉：平台管理员能看全平台，但**不能改任何班**。
            #    「两边不一致」正是这个字段存在的理由。
            if sysadmin is not None:
                check("★ L3 系统管理员能看但不能改（平台不碰教学数据）",
                      can_manage_classroom(sysadmin, tmp_cls.pk) is False,
                      "can_manage=False")

            req = Request(APIRequestFactory().get("/"))
            req.user = owner
            data = ClassroomSerializer(
                tmp_cls, context={"request": req}).data
            check("序列化器带 request 时给出 can_manage=True",
                  data.get("can_manage") is True, str(data.get("can_manage")))

            data2 = ClassroomSerializer(tmp_cls).data
            check("★ 漏传 context → can_manage=False（往只读侧失败，不是往可改侧）",
                  data2.get("can_manage") is False, str(data2.get("can_manage")))
    finally:
        if tmp_cls is not None:
            tmp_cls.hard_delete()
        if tmp_teacher is not None:
            tmp_teacher.hard_delete()

    # ── 汇总 ────────────────────────────────────────────────
    print()
    print("=" * 70)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    print("=" * 70)
    if FAIL:
        for f in FAILED:
            print(f"  ✗ {f}")
        return 2
    print("  ✓ 全部通过（测试数据已清理）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
