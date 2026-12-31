<script setup lang="ts">
import { computed } from 'vue'
import { computeBarRatios } from './vizMath'

export interface BarListItem {
  key: string | number
  label: string
  subLabel?: string
  value: number | null
  max?: number
  displayValue?: string
  tone?: 'brand' | 'success' | 'warning' | 'danger' | 'neutral'
}

const props = withDefaults(
  defineProps<{
    items: BarListItem[]
    max?: number
    emptyText?: string
  }>(),
  {
    max: undefined,
    emptyText: '数据不足',
  },
)

const ratios = computed(() => computeBarRatios(props.items, props.max))
</script>

<template>
  <div v-if="!items.length" class="viz-bars__empty">
    {{ emptyText }}
  </div>
  <ul v-else class="viz-bars">
    <li v-for="(item, idx) in items" :key="item.key" class="viz-bars__row">
      <div class="viz-bars__head">
        <span class="viz-bars__label">
          {{ item.label }}
          <small v-if="item.subLabel" class="viz-bars__sub">{{ item.subLabel }}</small>
        </span>
        <span class="viz-bars__val zf-num">
          {{ item.value === null ? '数据不足' : (item.displayValue ?? item.value) }}
        </span>
      </div>
      <div class="viz-bars__track">
        <div
          v-if="ratios[idx] !== null"
          class="viz-bars__fill"
          :class="`is-${item.tone ?? 'brand'}`"
          :style="{ width: `${Math.round((ratios[idx] ?? 0) * 1000) / 10}%` }"
        />
      </div>
    </li>
  </ul>
</template>

<style scoped>
.viz-bars__empty {
  padding: var(--zf-space-5) 0;
  text-align: center;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-tertiary);
}

.viz-bars {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--zf-space-3);
}

.viz-bars__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--zf-space-2);
  margin-bottom: var(--zf-space-1);
}

.viz-bars__label {
  font-size: var(--zf-text-sm);
  color: var(--zf-text-primary);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.viz-bars__sub {
  margin-left: var(--zf-space-2);
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}

.viz-bars__val {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-secondary);
  flex-shrink: 0;
}

.viz-bars__track {
  height: 6px;
  border-radius: var(--zf-radius-xs);
  background: var(--zf-bg-hover);
  overflow: hidden;
}

.viz-bars__fill {
  height: 100%;
  border-radius: var(--zf-radius-xs);
  background: var(--zf-viz-1);
  transition: width var(--zf-duration-base) var(--zf-ease-base);
}

.viz-bars__fill.is-success {
  background: var(--zf-mastery-4);
}
.viz-bars__fill.is-warning {
  background: var(--zf-mastery-2);
}
.viz-bars__fill.is-danger {
  background: var(--zf-mastery-0);
}
.viz-bars__fill.is-neutral {
  background: var(--zf-viz-5);
}
</style>
