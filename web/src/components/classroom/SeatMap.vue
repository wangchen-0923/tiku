<script setup lang="ts">
/**
 * 座位表画布：讲台地台 + 桌椅网格。
 *
 * ★★ **桌是物理单元，座位是分配单元**：
 *    一张桌 = 一个带边框的圆角容器，里面 `per` 个座位紧贴（2px），
 *    桌与桌之间才是走廊（单人 32 / 双人 28 / 三人 22）。
 *    没有这层容器，单人桌和双人桌在界面上长得一模一样 ——
 *    只差几个空隙，等于没表达出「教室长什么样」。
 *
 * ★★ 列宽按**座位格**算，不按「组」算：
 *    `grid-template-columns: repeat(lanes, minmax(88px, 1fr))`。
 *    88px = 4 字姓名（14px）56 + 左右内距 32 的下限；
 *    再窄就得换行，一行 5 个座位会把整排撑高，反而读不出「几排」。
 *    单人桌 12 列时必然溢出 → 横向滚动，**不缩字号**。
 *
 * ★ 地址由后端 `slots` 给，这里只按 `row/group/index` 摆位置。
 */
import type { SeatLayout, SeatPerson, SeatSlot, SeatSource } from '@/api/org'
import type { SeatTone } from '@/utils/masteryTone'
import SeatCell from './SeatCell.vue'

const props = defineProps<{
  layout: SeatLayout
  slots: SeatSlot[]
  occupant: Map<string, SeatPerson>
  tones: Map<number, SeatTone>
  mastery: Map<number, number | null>
  conflicts: Set<string>
  sources: Map<number, SeatSource>
  /**
   * `student_id → 收交状态`。收交图层才传；不传则格子不显示收交信息。
   * ★ 靠 `student_id`（账号）而不是 `roster_id`：收交数据是**作业名单**的，
   *   按人算；名册行 id 与作业名单行 id 是两套主键。
   */
  handIn?: Map<number, 'HANDED' | 'MISSING' | 'UNKNOWN' | 'NOT_IN_LIST'>
  /**
   * 每个座位的最小宽度（px），缺省 88。
   *
   * ★ 档案抽屉打开时 `.cls__main` 会留出 436px（V-133 的修法），9 列的班就放不下了 ——
   *   横向滚动能救，但右侧会有半截被裁的座位，老师不一定想到去滚。此时传一个更小的值
   *   （64）让整排缩进可视区；放不下时依旧可滚，`fit-content` 保证左端不会被吃掉（V-136）。
   */
  seatMin?: number
  /**
   * 被框选中的座位 key（仅收交图层）。
   * ★ 传 key 而不是 roster_id：同一名学生理论上只占一个座位，
   *   但「空位」没有 roster_id，框选时要能连空位一起算（再统一过滤）。
   */
  picked?: Set<string>
  /** 收交框选模式：关掉原生拖拽，把 pointer 手势留给框选 */
  pickMode?: boolean
}>()

/** 该座位对应学生的收交状态；非收交图层或缺账号时返回 null。 */
function handInOf(p: SeatPerson | undefined) {
  if (!props.handIn || !p || p.student_id == null) return null
  return props.handIn.get(p.student_id) ?? null
}

const emit = defineEmits<{
  (e: 'drop-on', slotKey: string): void
  (e: 'drag-start', person: SeatPerson): void
  /**
   * 点击格子 —— **只转发意图**，不在这里判断是「落位」还是「看档案」。
   *
   * ★ 这一层不知道有没有人正被选中；由 `OverviewPanel` 判断，
   *   因为 `selected`/`dragging` 是它的状态。
   */
  (e: 'click-cell', slotKey: string): void
  (e: 'hover-enter', detail: {
    person: SeatPerson
    slotKey: string
    rect: DOMRect
  }): void
  (e: 'hover-leave'): void
}>()

/** 走廊宽度：单人桌窄，要多给空隙才看得出「这是两组桌子」。 */
const aisle = () =>
  props.layout.per === 1 ? '32px' : props.layout.per === 3 ? '22px' : '28px'

function keyOf(row: number, group: number, index: number): string {
  // ★ 只用于**查表**，与后端 `addr()` 同规则；不用它生成任何要落库的值。
  return `${row}-${group * props.layout.per + index + 1}`
}

const sideSlots = (side: 'L' | 'R') =>
  props.slots.filter((s) => s.kind === 'SIDE' && s.side === side)
</script>

<template>
  <div class="sm">
    <!-- ══════ 讲台（虚线地台 = 讲桌 + 两侧座位）══════ -->
    <div class="sm__stage">
      <div class="sm__side">
        <SeatCell
          v-for="s in sideSlots('L')" :key="s.key"
          :slot-key="s.key"
          :person="occupant.get(s.key) ?? null"
          :tone="occupant.get(s.key) ? (tones.get(occupant.get(s.key)!.roster_id) ?? 'na') : 'na'"
          :mastery="occupant.get(s.key) ? (mastery.get(occupant.get(s.key)!.roster_id) ?? null) : null"
          :hand-in="handInOf(occupant.get(s.key))"
          :source="occupant.get(s.key) ? sources.get(occupant.get(s.key)!.roster_id) : null"
          :conflict="conflicts.has(s.key) && !!occupant.get(s.key)"
          :picked="picked?.has(s.key)"
          :draggable-seat="!pickMode"
          small
          @drag-start="emit('drag-start', $event)"
          @drop-on="emit('drop-on', $event)"
          @click-cell="emit('click-cell', $event)"
          @hover-enter="emit('hover-enter', $event)"
          @hover-leave="emit('hover-leave')"
        />
      </div>

      <div class="sm__podium">讲 台</div>

      <div class="sm__side">
        <SeatCell
          v-for="s in sideSlots('R')" :key="s.key"
          :slot-key="s.key"
          :person="occupant.get(s.key) ?? null"
          :tone="occupant.get(s.key) ? (tones.get(occupant.get(s.key)!.roster_id) ?? 'na') : 'na'"
          :mastery="occupant.get(s.key) ? (mastery.get(occupant.get(s.key)!.roster_id) ?? null) : null"
          :hand-in="handInOf(occupant.get(s.key))"
          :source="occupant.get(s.key) ? sources.get(occupant.get(s.key)!.roster_id) : null"
          :conflict="conflicts.has(s.key) && !!occupant.get(s.key)"
          :picked="picked?.has(s.key)"
          :draggable-seat="!pickMode"
          small
          @drag-start="emit('drag-start', $event)"
          @drop-on="emit('drop-on', $event)"
          @click-cell="emit('click-cell', $event)"
          @hover-enter="emit('hover-enter', $event)"
          @hover-leave="emit('hover-leave')"
        />
      </div>
    </div>

    <!-- ══════ 桌椅网格 ══════ -->
    <div class="sm__scroll">
      <div
        class="sm__grid"
        :style="{ gridTemplateColumns: `repeat(${layout.groups}, minmax(${layout.per * (seatMin ?? 88)}px, ${layout.per * 132}px))`,
                  gap: aisle() }"
      >
        <template v-for="row in layout.rows" :key="row">
          <div
            v-for="g in layout.groups" :key="`${row}-${g}`"
            class="sm__desk"
          >
            <SeatCell
              v-for="i in layout.per" :key="`${row}-${g}-${i}`"
              :slot-key="keyOf(row, g - 1, i - 1)"
              :person="occupant.get(keyOf(row, g - 1, i - 1)) ?? null"
              :tone="occupant.get(keyOf(row, g - 1, i - 1))
                ? (tones.get(occupant.get(keyOf(row, g - 1, i - 1))!.roster_id) ?? 'na') : 'na'"
              :mastery="occupant.get(keyOf(row, g - 1, i - 1))
                ? (mastery.get(occupant.get(keyOf(row, g - 1, i - 1))!.roster_id) ?? null) : null"
              :hand-in="handInOf(occupant.get(keyOf(row, g - 1, i - 1)))"
              :source="occupant.get(keyOf(row, g - 1, i - 1))
                ? sources.get(occupant.get(keyOf(row, g - 1, i - 1))!.roster_id) : null"
              :conflict="conflicts.has(keyOf(row, g - 1, i - 1))
                && !!occupant.get(keyOf(row, g - 1, i - 1))"
              :picked="picked?.has(keyOf(row, g - 1, i - 1))"
              :draggable-seat="!pickMode"
              @drag-start="emit('drag-start', $event)"
              @drop-on="emit('drop-on', $event)"
              @click-cell="emit('click-cell', $event)"
              @hover-enter="emit('hover-enter', $event)"
              @hover-leave="emit('hover-leave')"
            />
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.sm {
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-4);
}

/* 地台：宽度 = 讲桌 + 两侧座位，所以它比网格窄，必须居中。
   ★ `inline-flex` + `margin:auto` 不居中（会贴左）—— 用 flex + fit-content。 */
.sm__stage {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--zf-space-2);
  width: fit-content;
  margin: 0 auto;
  padding: var(--zf-space-2) var(--zf-space-3);
  border: 1px dashed var(--zf-border-strong);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
}

.sm__podium {
  /* ★ 必须 flex:none，否则被压成一半宽 */
  flex: none;
  min-width: 132px;
  padding: var(--zf-space-2) var(--zf-space-4);
  text-align: center;
  font-size: var(--zf-text-sm);
  letter-spacing: 4px;
  color: var(--zf-text-secondary);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
}

.sm__side {
  display: flex;
  gap: var(--zf-space-1);
}

.sm__side :deep(.seat) {
  width: 64px;
  height: 44px;
}

.sm__scroll {
  overflow-x: auto;
  padding-bottom: var(--zf-space-1);
}

.sm__grid {
  display: grid;
  /* ★ 上限 132px/座：只用 `1fr` 时，一个 8 座的小班会被拉成一整行超宽方块，
     看起来不像「教室」，而且姓名两侧空出大片留白。

     ★★ 居中不能用 `justify-content: center`：一旦内容比容器宽（9 列的班，或
     打开档案抽屉后 `.cls__main` 留出 436px），溢出会**均摊到两端**，而滚动容器
     只能滚到 `scrollWidth`，左端那半截永远滚不回来 —— 实测 45 个座位里左右各 5 个
     「看得见半格、点不到」（`elementFromPoint` 命中 `.cls`）。
     `width: fit-content` + `margin-inline: auto` 的效果是：放得下就居中，
     放不下时 margin 归零、从左边开始排，横向滚动能到达最左那一列。*/
  width: fit-content;
  margin-inline: auto;
}

/* 桌容器：一张桌一个框，里面 per 个座位紧贴 */
.sm__desk {
  display: flex;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  background: var(--zf-bg-subtle);
}

.sm__desk :deep(.seat) {
  flex: 1 1 0;
  min-width: 0;
  background: var(--zf-bg-surface);
}
</style>
