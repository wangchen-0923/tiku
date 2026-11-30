"""班级座位表 · 排布模型与算法（**纯函数，不碰数据库**）。

★★ 为什么单独一个模块：地址编码（`"3-5"` / `"L0"`）是全系统唯一的座位坐标语言。
  排座、渲染、导出、撤销、冲突校验**全部**依赖它。放在视图里或服务里，
  迟早会出现「导出算的地址与界面显示的地址不一致」——而那种错**不抛异常**，
  只会让老师贴到讲台上的座位表整排错位。

★★ 三层概念必须分清：

    layout（排布）   rows × groups × per + 讲台两侧人数 = 教室的物理形状
    slot（槽位）     由 layout 展开出的一个**位置**，有地址、有行列
    seat（座位）     slot + 一个人（或空）

  ★ 座位列数 **不是** 独立参数：`lanes = groups * per`。
    写成「8 列 + 列组数组 [2,2,2,2]」的话，换三人桌就得重写一遍，
    而且数组和列数会自相矛盾。

★★ 讲台两侧（`L0/R0/L1/R1`）**不参与自动分配**：
  它们不与网格连续编号，也不在 `order_keys()` 里。自动分配只铺网格 ——
  侧座是视线最差的位置，系统替老师决定「谁坐边角」是越权（见 28 文档 §4.4）。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Sequence

#: 教室横宽按「12 个单人座宽」计：1×12 = 2×6 = 3×4，三种桌型填满同一间教室。
DESK_MAX_GROUPS: dict[int, int] = {1: 12, 2: 6, 3: 4}

#: 讲台每侧最多几人。再多会挡第一排视线，且侧座属特殊位置、不该当常规容量。
SIDE_MAX = 2

MAX_ROWS = 12
MIN_ROWS = 1
SUPPORTED_PER = (1, 2, 3)
ORDERS = ("row", "col")
#: v1 只支持讲台在上。`BOTTOM` 在 schema 里保留，但**拒绝**，避免前端以为能用。
PODIUMS = ("TOP",)

#: 从未设置过排布时的默认值（**不落库**，只在响应里给）。
DEFAULT_LAYOUT: dict[str, Any] = {
    "rows": 5,
    "groups": 4,
    "per": 2,
    "side": {"l": 0, "r": 0},
    "order": "row",
    "podium": "TOP",
}


class SeatLayoutError(ValueError):
    """排布参数非法。`field` 指出是哪一项，消息必须能直接展示给老师。"""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class SeatLayout:
    """教室排布。构造后不可变 —— 它会被多个函数共享，改一半会算出两套地址。"""

    rows: int
    groups: int
    per: int
    side_l: int = 0
    side_r: int = 0
    order: str = "row"
    podium: str = "TOP"

    # ── 派生量 ──────────────────────────────────────────────

    @property
    def lanes(self) -> int:
        """座位列数。★ 不是参数，是 derived。"""
        return self.groups * self.per

    @property
    def capacity(self) -> int:
        """总座位数 = 网格 + 两侧。"""
        return self.rows * self.groups * self.per + self.side_l + self.side_r

    @property
    def grid_capacity(self) -> int:
        return self.rows * self.groups * self.per

    # ── 序列化 ──────────────────────────────────────────────

    def to_dict(self) -> dict[str, Any]:
        return {
            "rows": self.rows,
            "groups": self.groups,
            "per": self.per,
            "side": {"l": self.side_l, "r": self.side_r},
            "order": self.order,
            "podium": self.podium,
        }

    # ── 构造与校验 ──────────────────────────────────────────

    @classmethod
    def from_dict(cls, raw: Any) -> "SeatLayout":
        """从 JSON 解析。★ 每一项失败都要说清字段名与允许范围。"""
        if raw is None or raw == "":
            return cls.from_dict(DEFAULT_LAYOUT)
        if not isinstance(raw, dict):
            raise SeatLayoutError("layout", "排布参数必须是一个对象")

        _reject_unknown(raw, {"rows", "groups", "per", "side", "order", "podium"})

        per = _as_int(raw.get("per", DEFAULT_LAYOUT["per"]), "per")
        if per not in SUPPORTED_PER:
            raise SeatLayoutError("per", "每桌人数只能是 1、2、3")

        max_groups = DESK_MAX_GROUPS[per]
        groups = _as_int(raw.get("groups", DEFAULT_LAYOUT["groups"]), "groups")
        if not 1 <= groups <= max_groups:
            raise SeatLayoutError(
                "groups",
                f"每桌 {per} 人时最多 {max_groups} 组课桌"
                f"（教室宽 {DESK_MAX_GROUPS[1]} 个座位）",
            )

        rows = _as_int(raw.get("rows", DEFAULT_LAYOUT["rows"]), "rows")
        if not MIN_ROWS <= rows <= MAX_ROWS:
            raise SeatLayoutError("rows", f"排数需在 {MIN_ROWS}–{MAX_ROWS} 之间")

        side = raw.get("side") or {}
        if not isinstance(side, dict):
            raise SeatLayoutError("side", "讲台两侧人数必须是 {l, r} 对象")
        _reject_unknown(side, {"l", "r"})
        side_l = _as_int(side.get("l", 0), "side.l")
        side_r = _as_int(side.get("r", 0), "side.r")
        for name, val in (("side.l", side_l), ("side.r", side_r)):
            if not 0 <= val <= SIDE_MAX:
                raise SeatLayoutError(name, f"讲台两侧各最多 {SIDE_MAX} 人")

        order = str(raw.get("order") or "row")
        if order not in ORDERS:
            raise SeatLayoutError("order", "入座顺序只能是「横排」或「整组」")

        podium = str(raw.get("podium") or "TOP").upper()
        if podium not in PODIUMS:
            raise SeatLayoutError("podium", "暂只支持讲台在上")

        return cls(rows=rows, groups=groups, per=per, side_l=side_l,
                   side_r=side_r, order=order, podium=podium)

    # ── 槽位展开 ────────────────────────────────────────────

    def slot_key(self, row: int, group: int, index: int) -> str:
        """网格座地址：`"3-5"` = 第 3 排第 5 座（座号从 1 起，跨组连续）。"""
        return f"{row}-{group * self.per + index + 1}"

    def grid_slots(self) -> list[dict[str, Any]]:
        """网格槽位，按**渲染顺序**（排 → 组 → 桌内序号）展开。"""
        out: list[dict[str, Any]] = []
        for row in range(1, self.rows + 1):
            for group in range(self.groups):
                for index in range(self.per):
                    out.append({
                        "key": self.slot_key(row, group, index),
                        "row": row,
                        "col": group * self.per + index + 1,
                        "group": group,
                        "index": index,
                        "kind": "GRID",
                        "side": None,
                    })
        return out

    def side_slots(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for side, count in (("L", self.side_l), ("R", self.side_r)):
            for i in range(count):
                out.append({
                    "key": f"{side}{i}",
                    "row": 0,
                    "col": 0,
                    "group": None,
                    "index": i,
                    "kind": "SIDE",
                    "side": side,
                })
        return out

    def slots(self) -> list[dict[str, Any]]:
        return self.grid_slots() + self.side_slots()

    def valid_keys(self) -> set[str]:
        return {s["key"] for s in self.slots()}

    # ── 入座顺序 ────────────────────────────────────────────

    def order_keys(self) -> list[str]:
        """按入座顺序排列的**网格**地址（不含两侧）。

        `row`：横排往后（一排填满再下一排），教室常用。
        `col`：一组到底再换组（分组教学）。
        """
        grid = self.grid_slots()
        if self.order == "col":
            grid.sort(key=lambda s: (s["group"], s["index"], s["row"]))
        else:
            grid.sort(key=lambda s: (s["row"], s["group"], s["index"]))
        return [s["key"] for s in grid]


# ══════════════════════════════════════════════════════════════
#  座号推算（历史数据）
# ══════════════════════════════════════════════════════════════


def parse_seat_no(seat_no: str, layout: SeatLayout) -> str | None:
    """把老师手写的 `seat_no` 换算成 `seat_key`；认不出返回 `None`。

    ★★ 只认四种形态，其余一律不猜：

        "3-5"      → 第 3 排第 5 座
        "3排5座"   → 同上
        "3-5-2"    → 取前两段（末段是老师的附加信息，忽略）
        "25"       → 纯数字按整排换算（row=ceil(25/lanes)）

    ★ 不认「第三排靠窗」「讲台边」这类自由文本 —— 猜错的座位比空着更糟：
      老师会以为系统知道，然后按错的座位表贴出去。
    """
    raw = (seat_no or "").strip()
    if not raw:
        return None

    pairs = _split_pair(raw)
    if pairs is None:
        return None
    row, col = pairs
    if not (1 <= row <= layout.rows and 1 <= col <= layout.lanes):
        return None
    return f"{row}-{col}"


def _split_pair(raw: str) -> tuple[int, int] | None:
    """`"3-5"` / `"3排5座"` / `"3-5-2"` → `(3, 5)`。纯数字与自由文本返回 `None`。"""
    m = re.match(r"^(\d+)\s*[-－—_]\s*(\d+)", raw)
    if m:
        return int(m.group(1)), int(m.group(2))

    m = re.match(r"^(\d+)\s*排\s*[-—]?\s*(\d+)\s*座", raw)
    if m:
        return int(m.group(1)), int(m.group(2))

    return None


def seat_no_to_key(seat_no: str, layout: SeatLayout) -> str | None:
    """座号 → 地址（含纯数字换算）。"""
    raw = (seat_no or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        n = int(raw)
        lanes = layout.lanes
        if n < 1 or n > layout.grid_capacity:
            return None
        row = math.ceil(n / lanes)
        col = (n - 1) % lanes + 1
        return f"{row}-{col}"
    return parse_seat_no(raw, layout)


# ══════════════════════════════════════════════════════════════
#  分配与校验
# ══════════════════════════════════════════════════════════════


def auto_assign(
    layout: SeatLayout,
    roster_ids: Sequence[int],
    *,
    pinned: dict[int, str] | None = None,
    include_side: bool = False,
    order: str | None = None,
) -> dict[str, Any]:
    """按顺序把人生排到网格上。

    参数：
        roster_ids: 待排的人（**调用方按学号排序**，本函数不再排）
        pinned:     `{roster_id: seat_key}`，原样保留（地址合法且不重复时）
        include_side: 是否把讲台两侧也纳入自动分配（默认否，见模块头注释）
        order:      覆盖 layout.order（一键排座时可临时换顺序）

    返回：
        {"seats": {roster_id: key}, "unplaced": [roster_id], "capacity": n}
    """
    lay = layout if order is None or order == layout.order else SeatLayout(
        rows=layout.rows, groups=layout.groups, per=layout.per,
        side_l=layout.side_l, side_r=layout.side_r, order=order,
        podium=layout.podium,
    )

    free_keys = lay.order_keys()
    if include_side:
        free_keys += [s["key"] for s in lay.side_slots()]

    assigned: dict[int, str] = {}
    taken: set[str] = set()

    for rid, key in (pinned or {}).items():
        if key in free_keys and key not in taken:
            assigned[rid] = key
            taken.add(key)

    pending = [r for r in roster_ids if r not in assigned]
    pool = [k for k in free_keys if k not in taken]
    for rid in pending:
        if not pool:
            break
        assigned[rid] = pool.pop(0)

    unplaced = [r for r in roster_ids if r not in assigned]
    return {"seats": assigned, "unplaced": unplaced, "capacity": lay.capacity}


def find_conflicts(seats: dict[int, str], names: dict[int, str] | None = None
                  ) -> list[dict[str, Any]]:
    """同一地址两人。返回 `[{key, roster_ids, names}]`，供 409 直接展示。"""
    by_key: dict[str, list[int]] = {}
    for rid, key in seats.items():
        if key:
            by_key.setdefault(key, []).append(rid)
    out: list[dict[str, Any]] = []
    for key, rids in sorted(by_key.items()):
        if len(rids) > 1:
            out.append({
                "key": key,
                "roster_ids": sorted(rids),
                "names": [str((names or {}).get(r, r)) for r in sorted(rids)],
            })
    return out


def sort_seat_key(key: str) -> tuple:
    """地址排序键。`"10-2" < "2-1"` 是字符串序的经典错，这里给结构化键。

    ★ 名册/导出/测试都用它，别再写 `sorted(keys)`。
    """
    if not key:
        return (2, 0, 0)
    if key[0] in ("L", "R"):
        return (1 if key[0] == "L" else 1.5, int(key[1:] or 0), 0)
    parts = key.split("-")
    try:
        return (0, int(parts[0]), int(parts[1]))
    except (IndexError, ValueError):
        return (3, 0, 0)


# ══════════════════════════════════════════════════════════════
#  内部工具
# ══════════════════════════════════════════════════════════════


def _as_int(val: Any, field: str) -> int:
    try:
        return int(val)
    except (TypeError, ValueError) as exc:
        raise SeatLayoutError(field, f"{field} 必须是整数") from exc


def _reject_unknown(raw: dict, allowed: set[str]) -> None:
    extra = set(raw) - allowed
    if extra:
        # ★ 不静默丢弃：前端把 `sideL` 拼错成别的键时，
        #   如果忽略，老师会看到「设了 2 人却没有座位」且没有任何提示。
        raise SeatLayoutError(
            sorted(extra)[0], f"未知字段 `{sorted(extra)[0]}`")
