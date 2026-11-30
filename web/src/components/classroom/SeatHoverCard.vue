<script setup lang="ts">
/**
 * 座位悬停卡片 —— 「鼠标停在学生姓名上，先看一眼他是谁、坐哪、学得怎么样」。
 *
 * ★★ 为什么不是原生 `title`：
 *
 *    `title` 延迟约 1 秒、样式完全跟系统、不能换行排版，而且只能一行纯文本。
 *    这里要放 6 项（学号 / 座号 / 座位 / 账号绑定 / 掌握度 / 薄弱知识点），
 *    一行放不下 —— 而「放不下」的结果是老师不看，于是每次都得点开档案。
 *
 * ★★ 为什么由父级**单实例**渲染、这里只负责画：
 *
 *    ① 45 个格子各建一个 tooltip 实例，DOM 与事件监听都不划算；
 *    ② `.sm__scroll` 有 `overflow-x: auto`，按规范会把 `overflow-y` 一并变成
 *       `auto` —— 子级绝对定位的浮层会被**裁掉**（而且只在边缘几个座位发生，
 *       最容易漏测）。所以必须 `fixed` + `Teleport` 到 body。
 *
 * ★ 纯展示，**不承载任何操作**。点卡片只会让鼠标离开座位 → 卡片消失，
 *   所以卡片里不放按钮（放了也点不到，这是这类浮层最常见的坑）。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'

import type { SeatPerson, SeatSource } from '@/api/org'
import { TONE_LABEL, pct, toneColor, type SeatTone } from '@/utils/masteryTone'

const props = defineProps<{
  detail: { person: SeatPerson; slotKey: string; rect: DOMRect }
  mastery: number | null
  tone: SeatTone
  source: SeatSource | null
  /** 该生自己的薄弱知识点（已按掌握度升序），最多用 2 条 */
  weakNodes: Array<{ name: string; avg: number }>
}>()

const GAP = 8
const WIDTH = 260

const el = ref<HTMLElement | null>(null)
/** 实测卡片高度；首帧用估值，渲染完立刻修正（否则靠边座位会翻到屏外） */
const boxH = ref(190)

function measure(): void {
  if (el.value) boxH.value = el.value.offsetHeight
}

onMounted(measure)
watch(() => props.detail, () => void nextTick(measure))

const pos = computed(() => {
  const { rect } = props.detail
  const margin = 8
  // 水平：优先居中对齐格子，再夹到视口内
  let left = rect.left + rect.width / 2 - WIDTH / 2
  left = Math.min(Math.max(margin, left), window.innerWidth - WIDTH - margin)

  // 垂直：优先在下方；下方放不下就翻到上方；两边都放不下则贴底
  const below = rect.bottom + GAP
  const above = rect.top - boxH.value - GAP
  let top = below
  if (below + boxH.value > window.innerHeight - margin) {
    top = above >= margin ? above : Math.max(margin, window.innerHeight - boxH.value - margin)
  }
  return { left: `${left}px`, top: `${top}px`, width: `${WIDTH}px` }
})

const sourceLabel = computed(() => {
  if (props.source === 'LAYOUT') return ''
  if (props.source === 'SEAT_NO') return '按座号推算'
  if (props.source === 'STUDENT_NO') return '按学号推算'
  return ''
})

const toneText = computed(() => TONE_LABEL[String(props.tone)] ?? '')
const shownWeak = computed(() => props.weakNodes.slice(0, 2))
</script>

<template>
  <Teleport to="body">
    <div ref="el" class="hc" :style="pos" role="tooltip">
      <div class="hc__head">
        <span class="hc__name">{{ detail.person.display_name }}</span>
        <span
          class="hc__bind"
          :class="detail.person.is_bound ? 'hc__bind--on' : 'hc__bind--off'"
        >
          {{ detail.person.is_bound ? '已绑账号' : '未绑账号' }}
        </span>
      </div>
      <div class="hc__sub">
        学号 {{ detail.person.student_no }}
        <span class="hc__dot">·</span>
        座号 {{ detail.person.seat_no || '未填' }}
      </div>

      <div class="hc__rows">
        <div class="hc__row">
          <span class="hc__k">座位</span>
          <span class="hc__v">
            {{ detail.slotKey }}
            <em v-if="sourceLabel" class="hc__tag">{{ sourceLabel }}</em>
          </span>
        </div>
        <div class="hc__row">
          <span class="hc__k">掌握度</span>
          <span class="hc__v">
            <template v-if="mastery != null">
              <b>{{ pct(mastery) }}</b>
              <span class="hc__tone">{{ toneText }}</span>
            </template>
            <span v-else class="hc__na">数据不足</span>
          </span>
        </div>
        <div v-if="mastery != null" class="hc__bar">
          <i :style="{ width: pct(mastery), background: toneColor(tone) }" />
        </div>
      </div>

      <div v-if="shownWeak.length" class="hc__weak">
        <span class="hc__k">薄弱</span>
        <div class="hc__weak-list">
          <div v-for="n in shownWeak" :key="n.name" class="hc__weak-item">
            <span class="hc__weak-name">{{ n.name }}</span>
            <b>{{ pct(n.avg) }}</b>
          </div>
        </div>
      </div>

      <div class="hc__foot">点击查看档案</div>
    </div>
  </Teleport>
</template>

<style scoped>
.hc {
  position: fixed;
  z-index: 2600;
  padding: var(--zf-space-3);
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  background: var(--zf-bg-surface);
  border: 1px solid var(--zf-border);
  border-radius: var(--zf-radius-md);
  box-shadow: 0 8px 24px rgb(0 0 0 / 12%);
  pointer-events: none;
}

.hc__head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--zf-space-2);
}

.hc__name {
  font-size: var(--zf-text-md);
  font-weight: var(--zf-weight-semibold);
}

.hc__bind {
  flex: none;
  padding: 0 6px;
  font-size: var(--zf-text-xs);
  line-height: 18px;
  border-radius: var(--zf-radius-pill);
}

.hc__bind--on { color: var(--zf-success-deep, #1a7f52); background: var(--zf-success-bg, #e8f7ef); }
.hc__bind--off { color: var(--zf-warning-deep, #a06a00); background: #fff5e0; }

.hc__sub {
  margin-top: 2px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  font-variant-numeric: tabular-nums;
}

.hc__dot { margin: 0 4px; }

.hc__rows {
  margin-top: var(--zf-space-2);
  padding-top: var(--zf-space-2);
  border-top: 1px solid var(--zf-border-subtle);
}

.hc__row {
  display: flex;
  align-items: baseline;
  gap: var(--zf-space-2);
  line-height: 1.7;
}

.hc__k {
  flex: none;
  width: 42px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.hc__v {
  font-variant-numeric: tabular-nums;
}

.hc__tag {
  margin-left: 4px;
  padding: 0 4px;
  font-size: 10px;
  font-style: normal;
  color: var(--zf-brand-deep);
  background: var(--zf-brand-subtle);
  border-radius: var(--zf-radius-xs);
}

.hc__tone {
  margin-left: 6px;
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
}

.hc__na { color: var(--zf-text-tertiary); }

.hc__bar {
  height: 4px;
  margin: 2px 0 0 50px;
  background: var(--zf-bg-subtle);
  border-radius: var(--zf-radius-pill);
  overflow: hidden;
}

.hc__bar i {
  display: block;
  height: 100%;
  border-radius: var(--zf-radius-pill);
}

.hc__weak {
  display: flex;
  gap: var(--zf-space-2);
  margin-top: var(--zf-space-2);
  padding-top: var(--zf-space-2);
  border-top: 1px solid var(--zf-border-subtle);
}

.hc__weak-list { flex: 1 1 auto; min-width: 0; }

.hc__weak-item {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-2);
  font-size: var(--zf-text-xs);
  line-height: 1.6;
}

.hc__weak-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.hc__weak-item b { flex: none; font-variant-numeric: tabular-nums; }

.hc__foot {
  margin-top: var(--zf-space-2);
  padding-top: var(--zf-space-2);
  border-top: 1px solid var(--zf-border-subtle);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
</style>
