<script setup lang="ts">
import { computed } from 'vue'
import { computeSparklineGeometry } from './vizMath'

const props = withDefaults(
  defineProps<{
    values: Array<number | null>
    width?: number
    height?: number
    tone?: 'brand' | 'danger' | 'success' | 'neutral'
  }>(),
  {
    width: 72,
    height: 22,
    tone: 'brand',
  },
)

const geom = computed(() =>
  computeSparklineGeometry(props.values, props.width, props.height),
)
</script>

<template>
  <span class="viz-spark" :class="`is-${tone}`">
    <svg
      v-if="geom.status === 'series'"
      :width="width"
      :height="height"
      :viewBox="`0 0 ${width} ${height}`"
      class="viz-spark__svg"
      aria-hidden="true"
    >
      <polyline :points="geom.polyline" class="viz-spark__line" />
      <circle
        v-if="geom.lastPoint"
        :cx="geom.lastPoint.x"
        :cy="geom.lastPoint.y"
        r="2.5"
        class="viz-spark__dot"
      />
    </svg>
    <span v-else class="viz-spark__na" title="数据不足">—</span>
  </span>
</template>

<style scoped>
.viz-spark {
  display: inline-flex;
  align-items: center;
  vertical-align: middle;
}

.viz-spark__svg {
  display: block;
}

.viz-spark__line {
  fill: none;
  stroke: var(--zf-viz-1);
  stroke-width: 1.75;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.viz-spark__dot {
  fill: var(--zf-viz-1);
}

.viz-spark.is-danger .viz-spark__line {
  stroke: var(--zf-danger);
}
.viz-spark.is-danger .viz-spark__dot {
  fill: var(--zf-danger);
}

.viz-spark.is-success .viz-spark__line {
  stroke: var(--zf-success);
}
.viz-spark.is-success .viz-spark__dot {
  fill: var(--zf-success);
}

.viz-spark.is-neutral .viz-spark__line {
  stroke: var(--zf-viz-5);
}
.viz-spark.is-neutral .viz-spark__dot {
  fill: var(--zf-viz-5);
}

.viz-spark__na {
  font-size: var(--zf-text-xs);
  color: var(--zf-text-tertiary);
}
</style>
