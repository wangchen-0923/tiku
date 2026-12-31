<script setup lang="ts">
import { computed } from 'vue'

import { ICON_PATHS, type IconDef, type IconName } from './icons'

const props = withDefaults(
  defineProps<{
    name: IconName
    size?: 16 | 20
  }>(),
  {
    size: 16,
  },
)

const def = computed<IconDef>(() => ICON_PATHS[props.name])
</script>

<template>
  <svg
    class="zf-icon"
    :class="`zf-icon--${size}`"
    viewBox="0 0 24 24"
    aria-hidden="true"
  >
    <circle
      v-for="(c, idx) in def.circles ?? []"
      :key="`c${idx}`"
      :cx="c.cx"
      :cy="c.cy"
      :r="c.r"
    />
    <path v-for="(d, idx) in def.paths" :key="`p${idx}`" :d="d" />
  </svg>
</template>

<style scoped>
.zf-icon {
  fill: none;
  stroke: currentColor;
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
  flex: none;
  display: inline-block;
}

.zf-icon--16 {
  width: 16px;
  height: 16px;
}

.zf-icon--20 {
  width: 20px;
  height: 20px;
}
</style>
