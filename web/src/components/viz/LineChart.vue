<script setup lang="ts">
import { computed, ref } from 'vue'
import { computeLineGeometry, type LinePointInput } from './vizMath'

const props = withDefaults(
  defineProps<{
    data: LinePointInput[]
    width?: number
    height?: number
    unit?: string
    domain?: [number, number]
    activeIndex?: number | null
    emptyText?: string
    showArea?: boolean
  }>(),
  {
    width: 640,
    height: 156,
    unit: '',
    domain: undefined,
    activeIndex: null,
    emptyText: '数据不足',
    showArea: true,
  },
)

const emit = defineEmits<{
  'update:activeIndex': [idx: number | null]
  select: [item: LinePointInput, rawIndex: number]
}>()

const hoverRawIdx = ref<number | null>(null)
const currentRawIdx = computed(() =>
  props.activeIndex !== null && props.activeIndex !== undefined
    ? props.activeIndex
    : hoverRawIdx.value,
)

const padL = 40
const padR = 24
const padT = 22
const padB = 26

const geom = computed(() =>
  computeLineGeometry(props.data, {
    width: props.width,
    height: props.height,
    padL,
    padR,
    padT,
    padB,
    domain: props.domain,
  }),
)

const activePoint = computed(() => {
  if (currentRawIdx.value === null) return null
  return geom.value.points.find((p) => p.rawIndex === currentRawIdx.value) ?? null
})

function formatVal(val: number): string {
  const rounded = Math.abs(val) >= 10 || Number.isInteger(val) ? Math.round(val) : Number(val.toFixed(1))
  return `${rounded}${props.unit}`
}

function onEnter(rawIndex: number): void {
  hoverRawIdx.value = rawIndex
  emit('update:activeIndex', rawIndex)
}

function onLeave(): void {
  hoverRawIdx.value = null
  emit('update:activeIndex', null)
}
</script>

<template>
  <div class="viz-line" @mouseleave="onLeave">
    <div v-if="geom.status === 'empty'" class="viz-line__empty">
      {{ emptyText }}
    </div>

    <svg
      v-else
      :viewBox="`0 0 ${width} ${height}`"
      class="viz-line__svg"
      role="img"
      aria-label="趋势折线图"
    >
      <!-- Y 轴网格线与刻度 -->
      <g>
        <line
          v-for="(tick, idx) in geom.yTicks"
          :key="'g-' + idx"
          :x1="padL"
          :x2="width - padR"
          :y1="tick.y"
          :y2="tick.y"
          class="viz-line__grid"
        />
        <text
          v-for="(tick, idx) in geom.yTicks"
          :key="'t-' + idx"
          :x="padL - 8"
          :y="tick.y + 3.5"
          text-anchor="end"
          class="viz-line__axis zf-num"
        >
          {{ formatVal(tick.value) }}
        </text>
      </g>

      <!-- 悬停垂直参照线 -->
      <line
        v-if="activePoint"
        :x1="activePoint.x"
        :x2="activePoint.x"
        :y1="padT"
        :y2="height - padB"
        class="viz-line__crosshair"
      />

      <!-- 面积与折线（≥2 点） -->
      <template v-if="geom.status === 'series'">
        <path v-if="showArea && geom.areaPath" :d="geom.areaPath" class="viz-line__area" />
        <polyline :points="geom.polyline" class="viz-line__path" />
      </template>

      <!-- 数据点与标注 -->
      <g
        v-for="pt in geom.points"
        :key="pt.key"
        class="viz-line__node"
        @mouseenter="onEnter(pt.rawIndex)"
        @click="emit('select', data[pt.rawIndex], pt.rawIndex)"
      >
        <circle :cx="pt.x" :cy="pt.y" r="14" fill="transparent" />
        <circle
          :cx="pt.x"
          :cy="pt.y"
          :r="pt.active || currentRawIdx === pt.rawIndex ? 5 : 3.5"
          :class="[
            'viz-line__dot',
            { 'is-active': pt.active || currentRawIdx === pt.rawIndex },
          ]"
        >
          <title>{{ pt.meta ? `${pt.meta} · ` : '' }}{{ pt.label }}：{{ formatVal(pt.value) }}</title>
        </circle>
        <text
          :x="pt.x"
          :y="pt.y - 9"
          text-anchor="middle"
          :class="[
            'viz-line__val zf-num',
            { 'is-active': pt.active || currentRawIdx === pt.rawIndex },
          ]"
        >
          {{ formatVal(pt.value) }}
        </text>
        <text
          :x="pt.x"
          :y="height - 6"
          text-anchor="middle"
          class="viz-line__axis zf-num"
        >
          {{ pt.label }}
        </text>
      </g>

      <text
        v-if="geom.status === 'single'"
        :x="width / 2"
        :y="padT + 10"
        text-anchor="middle"
        class="viz-line__hint"
      >
        仅 1 次数据，暂无趋势连线
      </text>
    </svg>
  </div>
</template>

<style scoped>
.viz-line {
  width: 100%;
}

.viz-line__empty {
  padding: var(--zf-space-6) 0;
  text-align: center;
  font-size: var(--zf-text-sm);
  color: var(--zf-text-tertiary);
}

.viz-line__svg {
  width: 100%;
  height: auto;
  display: block;
}

.viz-line__grid {
  stroke: var(--zf-border-subtle);
  stroke-dasharray: 3 3;
}

.viz-line__crosshair {
  stroke: var(--zf-border-strong);
  stroke-dasharray: 3 3;
}

.viz-line__area {
  fill: var(--zf-brand-subtle);
  opacity: 0.65;
}

.viz-line__path {
  fill: none;
  stroke: var(--zf-viz-1);
  stroke-width: 2;
  stroke-linejoin: round;
  stroke-linecap: round;
}

.viz-line__node {
  cursor: pointer;
}

.viz-line__dot {
  fill: var(--zf-bg-surface);
  stroke: var(--zf-viz-1);
  stroke-width: 2;
  transition: r var(--zf-duration-fast) var(--zf-ease-fast);
}

.viz-line__dot.is-active {
  fill: var(--zf-viz-1);
  stroke: var(--zf-bg-surface);
  stroke-width: 2;
}

.viz-line__val {
  font-size: var(--zf-text-xs);
  fill: var(--zf-text-secondary);
}

.viz-line__val.is-active {
  font-weight: var(--zf-weight-semibold);
  fill: var(--zf-viz-1);
}

.viz-line__axis {
  font-size: var(--zf-text-xs);
  fill: var(--zf-text-tertiary);
}

.viz-line__hint {
  font-size: var(--zf-text-xs);
  fill: var(--zf-text-tertiary);
}
</style>
