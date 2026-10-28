"""配图挂载点的**唯一拼法**与快照读侧解析。

★★ 两条必须记住的事实：

1. **`attach_point` 是字符串（`OPTION_A`），不是 `QuestionOption` 外键。**
   `QuestionService.update_question()` 会把选项 `delete()` 后重建，`option.id`
   每次都变；字符串不随 id 变。导入链路一直用的就是这个形态
   （`ingest/figures.py`），改成外键等于全链路返工。

2. **「选项图」的唯一事实源是 `QuestionImage.attach_point`，不是快照 `options[]`。**
   快照 `options[]` 从来就没有 `image_asset_id` 键，而 `paper/serializers.py`
   与 `assignment/views.py` 都在 `o.get("image_asset_id")` → **恒 None 且不报错**，
   于是 F3（四选项全图）题在卷面与答题页上四个选项全空白。

   ★ 修法刻意选「读侧解析」而不是「往快照 options 里补一份键」：
     - 同一张图已经在 `images[]` 里，再存一份就是两处事实源，必然漂移；
     - 存量快照（已定稿卷）永不重新生成，补键方案需要回填才能修好历史数据。

3. **快照里的键名是 `images`，不是 `figures`。**
   三个读取方（试卷预览 / 答题页 / 练习）都写的 `snap.get("figures")`，
   而 `_build_snapshot()` 写的是 `images` → 对外永远是空数组。
   本模块的 `snapshot_images()` 是该键名的唯一入口，新增读取方请用它。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

#: 选项挂载点前缀，与 `FigureAttachPoint.OPTION_A` 等常量同一拼法
OPTION_ATTACH_PREFIX = "OPTION_"

#: 快照里配图列表的键名（★ `_build_snapshot()` 写的就是这个）
SNAPSHOT_IMAGES_KEY = "images"


def option_attach_point(label: object) -> str:
    """选项字母 → 挂载点字符串。

    ★ 做 `strip().upper()` 是刻意的：从 PDF 抽出来的选项字母常带空格
      （`" A"`），不规整化就会拼出 `OPTION_ A` —— 落库能存、读回查不到，
      属于典型的「键对不上但不报错」。
    """
    return f"{OPTION_ATTACH_PREFIX}{str(label or '').strip().upper()}"


def is_option_attach_point(attach_point: object) -> bool:
    return str(attach_point or "").startswith(OPTION_ATTACH_PREFIX)


def snapshot_images(snapshot: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """取快照里的配图列表（`images`）。

    对外 API 字段仍叫 `figures`（前端契约），但快照内的键是 `images`。
    这个函数是那个键名的唯一出口，别在业务代码里再写 `snap["images"]`。
    """
    return list((snapshot or {}).get(SNAPSHOT_IMAGES_KEY) or [])


def option_image_map(
    images: Iterable[Mapping[str, Any]] | None,
) -> dict[str, int]:
    """`{attach_point: asset_id}`，只收选项类挂载点。

    同一点挂多张时取**先出现的一张**（快照已按 `seq_in_question` 排序，
    卷面 A~D 每个位置只放一张）。没有 `asset_id` 的记录（图已被删）跳过。
    """
    out: dict[str, int] = {}
    for im in images or []:
        point = im.get("attach_point")
        if not is_option_attach_point(point):
            continue
        asset_id = im.get("asset_id")
        if not asset_id:
            continue
        out.setdefault(str(point), int(asset_id))
    return out


def resolve_option_images(
    options: Sequence[Mapping[str, Any]] | None,
    images: Iterable[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """给快照选项补上 `image_asset_id`（读侧解析，不写回快照）。

    只在缺键时补，已有值不覆盖 —— 这样将来即便快照真带上该键，
    本函数也不会与它打架。
    """
    mapping = option_image_map(images)
    if not mapping:
        return [dict(o) for o in (options or [])]
    out: list[dict[str, Any]] = []
    for o in options or []:
        item = dict(o)
        if not item.get("image_asset_id"):
            asset_id = mapping.get(option_attach_point(item.get("label")))
            if asset_id:
                item["image_asset_id"] = asset_id
        out.append(item)
    return out
