<script setup lang="ts">
/**
 * 一个座位格。
 *
 * ★★ 四种状态必须**一眼可分**，这是座位表相对「流式网格」的全部价值：
 *
 *      空位      虚线框 + 「空」            —— 有座无人，可拖人进来
 *      有人      姓名 + 掌握度色条        —— 强弱只看色条与百分比
 *      未绑账号  右下 5px 橙点（不写字）   —— 42 个格子写 42 遍「未绑」是噪音
 *      冲突      右上 `×2` 红角标          —— 同一座位两人，保存会被拦住
 *
 * ★ 没有名次、没有积分、没有进退箭头：`rank_in_class` 只存不默认展示。
 */
import { computed } from 'vue'

import type { SeatPerson, SeatSource } from '@/api/org'
import { pct, toneColor, toneTint, type SeatTone } from '@/utils/masteryTone'

const props = defineProps<{
  slotKey: string
  person: SeatPerson | null
  tone: SeatTone
  mastery: number | null
  conflict?: boolean
  source?: SeatSource | null
  /** 讲台两侧的座位更窄，字号要降一档 */
  small?: boolean
  /**
   * 收交状态（仅「登记收交」图层会传）。
   *
   * ★ 传了它就用**收交配色**盖掉掌握度配色：同一屏不能两套颜色语义，
   *   否则老师看到绿色会以为是「已掌握」而不是「已交」。
   *   `UNKNOWN` 不染色（未登记就是未登记，别用灰色暗示「没交」）。
   */
  handIn?: 'HANDED' | 'MISSING' | 'UNKNOWN' | 'NOT_IN_LIST' | null
  /**
   * 是否被「框选」选中（仅收交图层）。
   * ★ 用独立的高亮环，不改底色：底色已经是收交状态，再改就分不清
   *   「选中的未交」和「选中的已交」。
   */
  picked?: boolean
  /**
   * 是否允许原生拖拽（默认允许）。
   * ★ 收交图层的框选必须传 false：HTML5 拖拽一旦启动就会吞掉 pointermove，
   *   划过去只会选中第一格 —— 表现成「框选坏了」，实际是两种手势打架。
   */
  draggableSeat?: boolean
}>()

const HAND_IN_TEXT: Record<string, string> = {
  HANDED: '已交',
  MISSING: '未交',
  UNKNOWN: '未登记',
  NOT_IN_LIST: '不在名单',
}

/** 收交图层的底色：绿=已交、红=未交、未登记/不在名单不染 */
const handInTint = computed(() => {
  if (props.handIn === 'HANDED') {
    return 'color-mix(in srgb, var(--zf-mastery-4) 14%, transparent)'
  }
  if (props.handIn === 'MISSING') {
    return 'color-mix(in srgb, var(--zf-mastery-0) 16%, transparent)'
  }
  return undefined
})

const emit = defineEmits<{
  (e: 'drag-start', person: SeatPerson): void
  (e: 'drop-on', slotKey: string): void
  /**
   * 点击格子的**意图**（不是动作）。
   *
   * 父级按「当前有没有选中的人」决定它是「落位」还是「打开档案」 ——
   * 这条判断不能放在这里：格子本身不知道有没有人正被选中。
   */
  (e: 'click-cell', slotKey: string): void
  /**
   * 悬停（供信息卡片定位）。
   *
   * ★★ 为什么不用原生 `title`：它延迟约 1 秒、样式完全不可控、
   *    且只能是一行纯文本。而这里要显示 6 项（学号 / 座号 / 座位 /
   *    账号绑定 / 掌握度 / 薄弱知识点），一行放不下。
   * ★ 卡片由父级**单实例**渲染：45 个格子各建一个 tooltip 实例
   *    在 DOM 与事件监听上都不划算，而且 `.sm__scroll` 的
   *    `overflow-x:auto` 会把子级绝对定位的浮层裁掉。
   */
  (e: 'hover-enter', detail: {
    person: SeatPerson
    slotKey: string
    rect: DOMRect
  }): void
  (e: 'hover-leave'): void
}>()

function onDragStart(ev: DragEvent): void {
  if (!props.person) return
  // ★ 必须 setData，否则 Firefox 不触发 drop
  ev.dataTransfer?.setData('text/plain', String(props.person.roster_id))
  if (ev.dataTransfer) ev.dataTransfer.effectAllowed = 'move'
  emit('hover-leave')
  emit('drag-start', props.person)
}

function onEnter(ev: MouseEvent): void {
  if (!props.person) return
  emit('hover-enter', {
    person: props.person,
    slotKey: props.slotKey,
    rect: (ev.currentTarget as HTMLElement).getBoundingClientRect(),
  })
}
</script>

<template>
  <div
    class="seat"
    :class="{
      'seat--empty': !person,
      'seat--small': small,
      'seat--conflict': conflict,
      'seat--picked': picked,
    }"
    :style="person ? { background: handInTint ?? toneTint(tone) } : undefined"
    :draggable="!!person && draggableSeat"
    :data-seat="slotKey"
    :data-roster="person ? person.roster_id : ''"
    :title="person ? undefined : `空位 ${slotKey} —— 可把未排座的学生拖到这里`"
    :aria-label="person
      ? `座位 ${slotKey}：${person.display_name}`
      : `空位 ${slotKey}`"
    @dragstart="onDragStart"
    @mouseenter="onEnter"
    @mouseleave="emit('hover-leave')"
    @dragover.prevent
    @drop.prevent="emit('drop-on', slotKey)"
    @click="emit('click-cell', slotKey)"
  >
    <template v-if="person">
      <i class="seat__bar" :style="{ background: toneColor(tone) }" aria-hidden="true" />
      <span class="seat__name">{{ person.display_name }}</span>
      <!-- ★ 收交图层不显示百分比：同一个位置两种数字（掌握度 % / 交没交），
           老师无法区分这是哪一层 -->
      <span v-if="handIn" class="seat__pct" :class="`seat__pct--${handIn}`">
        {{ HAND_IN_TEXT[handIn] }}
      </span>
      <span v-else-if="mastery != null" class="seat__pct">{{ pct(mastery) }}</span>
      <i v-if="!person.is_bound" class="seat__dot" aria-hidden="true" />
      <em v-if="conflict" class="seat__x">×2</em>
    </template>
    <span v-else class="seat__vacant">空</span>
  </div>
</template>

<style scoped>
.seat {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  height: 52px;
  padding: var(--zf-space-1) var(--zf-space-2);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-sm);
  background: var(--zf-bg-surface);
  /* ★ 单击的主操作是「看档案」，所以是 pointer 而不是 grab。
     grab 会让光标在悬停时就暗示「抓住移动」，但单击并不会移动 ——
     真正的移动靠拖拽与点选落位。 */
  cursor: pointer;
  user-select: none;
  overflow: hidden;
}

.seat:active:not(.seat--empty) { cursor: grabbing; }

.seat:focus-visible,
.seat:hover {
  border-color: var(--zf-brand);
}

.seat--empty {
  border-style: dashed;
  border-color: var(--zf-border-strong);
  background: transparent;
  cursor: default;
  color: var(--zf-text-tertiary);
}

/* 色条：强弱的第一视觉通道，3px 足够，不能再粗（会挤掉姓名） */
.seat__bar {
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 3px;
  border-radius: var(--zf-radius-sm) 0 0 var(--zf-radius-sm);
}

.seat__name {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  line-height: 1.2;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.seat__pct--HANDED { color: var(--zf-mastery-4); font-weight: var(--zf-weight-semibold); }
.seat__pct--MISSING { color: var(--zf-mastery-0); font-weight: var(--zf-weight-semibold); }
.seat__pct--UNKNOWN { color: var(--zf-text-tertiary); }
.seat__pct--NOT_IN_LIST { color: var(--zf-text-tertiary); font-size: 10px; }

.seat__pct {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
  line-height: 1;
}

.seat--small .seat__name { font-size: var(--zf-text-xs); }
.seat--small .seat__pct { display: none; }

.seat__vacant {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

/* 未绑账号：5px 橙点，不写字 */
.seat__dot {
  position: absolute;
  right: 4px;
  bottom: 4px;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: #f59e0b;
}

.seat--conflict {
  border-color: var(--zf-danger);
  border-style: solid;
}

/* 框选中的格子：外环 + 内侧一圈白，保证在任何底色上都看得见 */
.seat--picked {
  border-color: var(--zf-brand);
  box-shadow: 0 0 0 2px var(--zf-brand), inset 0 0 0 2px #fff;
  z-index: 1;
}

.seat__x {
  position: absolute;
  top: 0;
  right: 0;
  padding: 0 3px;
  font-size: 10px;
  font-style: normal;
  line-height: 14px;
  color: #fff;
  background: var(--zf-danger);
  border-radius: 0 var(--zf-radius-sm) 0 var(--zf-radius-sm);
}
</style>
